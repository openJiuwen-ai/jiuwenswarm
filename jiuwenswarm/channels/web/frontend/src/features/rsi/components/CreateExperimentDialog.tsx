/**
 * RSI 创建实验弹窗（分支：Harness / 产物·论文 / 产物·程序 / 产物·演示文稿）。
 * 字段对齐契约 §6.1 task.create 入参。数据集走 rsi.dataset.validate，
 * 数据集路径复用 path.select_files（单文件），产物路径沿用 path.select_directory；
 * 演示文稿基线 PPTX 走 selectLocalFiles（单文件）。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Copy } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Input, Select } from '../../../components/ui';
import { rsiDatasetValidate, rsiTaskCreate, rsiTrainingStart, uploadRsiPptAsset } from '../rsiApi';
import type { RsiArtifactType, RsiScenario, RsiTaskCreateParams, RsiTaskListItem, RsiTaskStatus } from '../types';
import { selectProjectDirectory } from '../../../features/workspace/projectDirectoryPicker';
import { selectLocalFiles } from '../../../features/workspace/localFilePicker';
import { useSessionStore } from '../../../stores/sessionStore';
import TipIcon from '../../../assets/tip.svg?react';
import type { ModelEntry } from '../../../types';

const RSI_DATASET_FIELD_SCHEMA = `{
  "cases": [
    {
      "case_id": "string",
      "input": "string",
      "assets": ["string"],
      "reference": {
        "answer": "string",
        "rubric": ["string"],
        "files": ["string"]
      }
    }
  ]
}`;

function DatasetFieldTipContent({ title, content }: { title: string; content: string }) {
  const [copied, setCopied] = useState(false);
  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  }, [content]);

  return (
    <>
      <div className="rsi-create-dialog__rich-tip__title">
        <span>{title}</span>
        <button
          type="button"
          className={'rsi-create-dialog__rich-tip__copy' + (copied ? ' rsi-create-dialog__rich-tip__copy--copied' : '')}
          onClick={handleCopy}
          aria-label={copied ? '已复制' : '复制'}
        >
          {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
        </button>
      </div>
      <pre>{content}</pre>
    </>
  );
}

interface CreateExperimentDialogProps {
  open: boolean;
  onClose: () => void;
  onCreated: (item: RsiTaskListItem) => void;
}

type Branch = 'HARNESS' | 'PAPER' | 'PROGRAM' | 'PRESENTATION';

const DEFAULT_RSI_PACKAGE_ID = '';
/** Presentation FlowConfig default is 43200s (12h). Allow fractional hours (e.g. 0.1 = 6 min). */
const DEFAULT_MAX_RUNTIME_HOURS = 12;
const MIN_MAX_RUNTIME_HOURS = 0.1;
const MAX_MAX_RUNTIME_HOURS = 72;
const DEFAULT_MAX_ITERATIONS = 3;
const MIN_MAX_ITERATIONS = 1;

interface FormState {
  name: string;
  scenario: RsiScenario;
  artifactType: RsiArtifactType;
  optimizer: string;
  tester: string;
  datasetFile: string;
  evaluationMethod: string;
  maxIterations: number;
  /** Presentation wall-clock budget in hours (converted to seconds on submit). */
  maxRuntimeHours: number;
  optimizationInstruction: string;
  artifactPath: string;
  templateFile: File | null;
  materialFiles: File[];
  pptBackend: 'html' | 'relay_native';
  webProxy: string;
}

function defaultForm(): FormState {
  return {
    name: '',
    scenario: 'HARNESS',
    artifactType: 'PAPER',
    optimizer: '',
    tester: '',
    datasetFile: '',
    evaluationMethod: 'agent',
    maxIterations: DEFAULT_MAX_ITERATIONS,
    maxRuntimeHours: DEFAULT_MAX_RUNTIME_HOURS,
    optimizationInstruction: '',
    artifactPath: '',
    templateFile: null,
    materialFiles: [],
    pptBackend: 'html',
    webProxy: '',
  };
}

const MATERIAL_EXTENSIONS = new Set([
  '.pdf', '.docx', '.pptx', '.xlsx', '.csv', '.txt', '.md', '.png', '.jpg', '.jpeg', '.webp',
]);
const LEGACY_MATERIAL_EXTENSIONS = new Set(['.doc', '.ppt', '.xls']);
const MAX_MATERIAL_FILES = 5;
const MAX_MATERIAL_FILE_BYTES = 20 * 1024 * 1024;
const MAX_MATERIAL_TOTAL_BYTES = 50 * 1024 * 1024;

function fileExtension(name: string): string {
  const index = name.lastIndexOf('.');
  return index >= 0 ? name.slice(index).toLowerCase() : '';
}

export function materialFileError(files: File[], translate: (key: string) => string): string {
  if (files.length > MAX_MATERIAL_FILES) return translate('rsi.createDialog.presentationMaterialsTooMany');
  if (files.some((file) => LEGACY_MATERIAL_EXTENSIONS.has(fileExtension(file.name)))) {
    return translate('rsi.createDialog.presentationMaterialsLegacy');
  }
  if (files.some((file) => !MATERIAL_EXTENSIONS.has(fileExtension(file.name)))) {
    return translate('rsi.createDialog.presentationMaterialsType');
  }
  if (files.some((file) => file.size > MAX_MATERIAL_FILE_BYTES)) {
    return translate('rsi.createDialog.presentationMaterialsTooLarge');
  }
  const total = files.reduce((sum, file) => sum + file.size, 0);
  if (total > MAX_MATERIAL_TOTAL_BYTES) return translate('rsi.createDialog.presentationMaterialsTotal');
  return '';
}

export function CreateExperimentDialog({ open, onClose, onCreated }: CreateExperimentDialogProps) {
  const { t } = useTranslation();
  const [form, setForm] = useState<FormState>(defaultForm);
  const [showErrors, setShowErrors] = useState(false);
  const [submitError, setSubmitError] = useState('');
  const [materialError, setMaterialError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [datasetValid, setDatasetValid] = useState<null | { valid: boolean; count: number | null }>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const templateInputRef = useRef<HTMLInputElement>(null);
  const materialsInputRef = useRef<HTMLInputElement | null>(null);

  const branch: Branch = form.scenario === 'HARNESS' ? 'HARNESS' : form.artifactType;

  // Reactive validation: recomputes on every form field change.
  const validationErrors = useMemo((): Record<string, string> => {
    const e: Record<string, string> = {};
    if (!form.name.trim()) e.name = t('rsi.createDialog.validation.nameRequired');
    if (branch === 'HARNESS' && !form.datasetFile) e.dataset = t('rsi.createDialog.validation.datasetRequired');
    if (!form.optimizer) e.optimizer = t('rsi.createDialog.validation.optimizerRequired');
    if (branch === 'HARNESS' && !form.tester) e.tester = t('rsi.createDialog.validation.testerRequired');
    if (branch === 'PAPER' && !form.optimizationInstruction.trim() && !form.artifactPath) {
      e.paper = t('rsi.createDialog.validation.paperOrInstruction');
    }
    if (branch === 'PRESENTATION' && !form.optimizationInstruction.trim() && !form.artifactPath) {
      e.presentation = t('rsi.createDialog.validation.presentationOrInstruction');
    }
    if (branch === 'PROGRAM' && !form.artifactPath) {
      e.program = t('rsi.createDialog.validation.programRequired');
    }
    if (branch !== 'PROGRAM') {
      const iterations = form.maxIterations;
      if (
        !Number.isFinite(iterations) ||
        !Number.isInteger(iterations) ||
        iterations < MIN_MAX_ITERATIONS
      ) {
        e.maxIterations = t('rsi.createDialog.validation.maxIterationsInvalid');
      }
    }
    if (branch === 'PRESENTATION') {
      const hours = form.maxRuntimeHours;
      if (
        !Number.isFinite(hours) ||
        hours < MIN_MAX_RUNTIME_HOURS ||
        hours > MAX_MAX_RUNTIME_HOURS
      ) {
        e.maxRuntime = t('rsi.createDialog.validation.maxRuntimeInvalid');
      }
    }
    return e;
  }, [form, branch, t]);

  const hasValidationErrors = Object.keys(validationErrors).length > 0;
  const isArtifact = form.scenario === 'ARTIFACT';

  // 选择数据集路径后自动校验
  useEffect(() => {
    if (!form.datasetFile) {
      setDatasetValid(null);
      return;
    }
    let cancelled = false;
    void rsiDatasetValidate({
      input_file: form.datasetFile,
      scenario: form.scenario,
      artifact_type: form.scenario === 'ARTIFACT' ? form.artifactType : undefined,
    })
      .then((res) => {
        if (!cancelled) setDatasetValid({ valid: res.valid, count: res.sample_count });
      })
      .catch(() => {
        if (!cancelled) setDatasetValid({ valid: false, count: null });
      })
      .finally(() => {});
    return () => {
      cancelled = true;
    };
  }, [form.datasetFile, form.scenario, form.artifactType]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  // Reset form and error state when the dialog is closed.
  useEffect(() => {
    if (!open) {
      setForm(defaultForm());
      setMaterialError('');
      setDatasetValid(null);
      setShowErrors(false);
      setSubmitError('');
    }
  }, [open]);

  // 切换实验场景（Harness 优化 vs 产物优化）
  const switchScenario = useCallback((s: RsiScenario) => {
    setDatasetValid(null);
    setShowErrors(false);
    setForm((f) => {
      if (s === 'HARNESS')
        return {
          ...f,
          scenario: 'HARNESS',
          artifactType: 'PAPER',
          artifactPath: '',
          templateFile: null,
          materialFiles: [],
          optimizationInstruction: '',
          webProxy: '',
        };
      // 产物优化默认选论文
      return { ...f, scenario: 'ARTIFACT', artifactType: 'PAPER', tester: '' };
    });
  }, []);

  // 切换产物子类型（论文 / 程序 / 演示文稿）
  const switchArtifactType = useCallback((at: RsiArtifactType) => {
    setShowErrors(false);
    setForm((f) => {
      if (at === 'PAPER') {
        return {
          ...f,
          artifactType: 'PAPER',
          artifactPath: '',
          templateFile: null,
          materialFiles: [],
          webProxy: f.webProxy,
        };
      }
      if (at === 'PRESENTATION') {
        return {
          ...f,
          artifactType: 'PRESENTATION',
          artifactPath: '',
          webProxy: '',
          maxIterations: Math.max(
            Number.isFinite(f.maxIterations) ? Math.trunc(f.maxIterations) : DEFAULT_MAX_ITERATIONS,
            MIN_MAX_ITERATIONS,
          ),
        };
      }
      return {
        ...f,
        artifactType: 'PROGRAM',
        artifactPath: '',
        templateFile: null,
        materialFiles: [],
        optimizationInstruction: '',
        webProxy: '',
        maxIterations: DEFAULT_MAX_ITERATIONS,
      };
    });
  }, []);

  const update = useCallback(<K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((f) => ({ ...f, [key]: value }));
  }, []);

  const pickPath = useCallback(
    async (target: 'dataset' | 'artifact') => {
      if (target === 'dataset') {
        const fileResult = await selectLocalFiles(false);
        const file = fileResult.ok ? fileResult.files[0] : undefined;
        if (!file?.path) return;
        update('datasetFile', file.path);
        setDatasetValid(null);
        return;
      }
      if (branch === 'PRESENTATION') {
        const fileResult = await selectLocalFiles(false);
        const file = fileResult.ok ? fileResult.files[0] : undefined;
        if (!file?.path) return;
        update('artifactPath', file.path);
        return;
      }
      const result = await selectProjectDirectory();
      if (!result.ok || !result.path) return;
      update('artifactPath', result.path);
    },
    [branch, update],
  );


  const handleSubmit = useCallback(async () => {
    setShowErrors(true);
    setSubmitError('');
    if (hasValidationErrors) return;
    setSubmitting(true);
    try {
      const templatePath =
        branch === 'PRESENTATION' && form.templateFile
          ? await uploadRsiPptAsset([form.templateFile], 'template')
          : null;
      const materialsPath =
        branch === 'PRESENTATION' && form.materialFiles.length
          ? await uploadRsiPptAsset(form.materialFiles, 'material')
          : null;
      const createParams: RsiTaskCreateParams =
        branch === 'HARNESS'
          ? {
              scenario: 'HARNESS',
              input_file: form.datasetFile,
              package_id: DEFAULT_RSI_PACKAGE_ID,
              name: form.name.trim(),
              model_refs: {
                optimizer: form.optimizer,
                tester: form.tester,
              },
              max_iterations: form.maxIterations,
              evaluation_method: form.evaluationMethod === 'agent' ? 'llm_as_judge' : 'script_based',
            }
          : {
              scenario: 'ARTIFACT',
              artifact_type: form.artifactType,
              name: form.name.trim(),
              model_refs: {
                optimizer: form.optimizer,
              },
              ...(branch !== 'PROGRAM' ? { max_iterations: form.maxIterations } : {}),
              ...(branch === 'PRESENTATION'
                ? {
                    // Do not silently clamp here — validation already enforces the range.
                    max_runtime_seconds: Math.round(form.maxRuntimeHours * 3600),
                    ppt_backend: form.pptBackend,
                  }
                : {}),
              ...(form.optimizationInstruction ? { optimization_instruction: form.optimizationInstruction } : {}),
              ...(form.artifactPath.trim()
                ? { artifact_path: form.artifactPath.trim() }
                : {}),
              ...(templatePath ? { template_path: templatePath } : {}),
              ...(materialsPath ? { materials_path: materialsPath } : {}),
              ...(branch === 'PAPER' && form.webProxy.trim() ? { web_proxy: form.webProxy.trim() } : {}),
            };
      const res = await rsiTaskCreate(createParams);
      let nextStatus: RsiTaskStatus = res.status;
      try {
        const started = await rsiTrainingStart(res.task_id);
        nextStatus = started.status;
      } catch {
        /* 启动失败保留 CREATED，不阻断创建反馈 */
      }

      // 勿再 await rsiTaskList：training.start 后 AgentServer 会立刻跑 PPT flow，
      // 同连接上的 list 常被堵住数秒，弹窗表现为「点击创建卡死」。
      // 用 create/start 结果乐观写入列表即可；推送/详情拉取会补齐字段。
      const item: RsiTaskListItem = {
        task_id: res.task_id,
        name: form.name.trim(),
        scenario: form.scenario,
        artifact_type: form.scenario === 'ARTIFACT' ? form.artifactType : null,
        status: nextStatus,
        iter: { current: 0, total: form.maxIterations },
        score: null,
        best: null,
        base: null,
        gain: null,
        running: nextStatus === 'RUNNING' || nextStatus === 'QUEUED',
        created_at: new Date().toISOString(),
      };
      onCreated(item);
      onClose();
      setForm(defaultForm());
      setMaterialError('');
      setDatasetValid(null);
      setShowErrors(false);
    } catch (e) {
      console.error('[rsi] create failed', e);
      setSubmitError(e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(false);
    }
  }, [form, branch, hasValidationErrors, onCreated, onClose]);

  // 程序优化无"最大迭代轮次"字段（样式概要明确）
  const showMaxIterations = branch !== 'PROGRAM';
  const materialsName = form.materialFiles.map((file) => file.name).join('、');

  return (
    <dialog
      ref={dialogRef}
      className="rsi-config-dialog rsi-create-drawer"
      aria-labelledby="rsi-create-title"
      data-testid="rsi-create-dialog"
      onClick={(event) => {
        if (event.target === dialogRef.current) onClose();
      }}
    >
      <div className="rsi-create-dialog__inner">
        <div className="rsi-create-dialog__header">
          <h2 id="rsi-create-title" style={{ fontSize: 16, fontWeight: 600 }}>
            {t('rsi.createDialog.title')}
          </h2>
          <button type="button" className="rsi-create-dialog__close" onClick={onClose} aria-label="close">
            ×
          </button>
        </div>

        {form.artifactType === 'PROGRAM' && (
          <div className="rsi-create-dialog__info-bar">
            <TipIcon className="w-3.5 h-3.5 shrink-0" />
            <span>{t('rsi.createDialog.infoBar')}</span>
          </div>
        )}

        {branch === 'PAPER' && (
          <div className="rsi-create-dialog__info-bar">
            <TipIcon className="w-3.5 h-3.5 shrink-0" />
            <span>{t('rsi.createDialog.paperInfoBar')}</span>
          </div>
        )}

        {branch === 'PRESENTATION' && (
          <div className="rsi-create-dialog__info-bar">
            <TipIcon className="w-3.5 h-3.5 shrink-0" />
            <span>{t('rsi.createDialog.presentationInfoBar')}</span>
          </div>
        )}

        {/* 基础字段 */}
        <Field label={t('rsi.createDialog.nameLabel')}>
          <Input
            value={form.name}
            onChange={(value) => update('name', value)}
            placeholder={t('rsi.createDialog.namePlaceholder')}
            invalid={showErrors && Boolean(validationErrors.name)}
          />
          {showErrors && validationErrors.name && <Err text={validationErrors.name} />}
        </Field>

        <Field label={t('rsi.createDialog.typeLabel')}>
          <div className="rsi-create-dialog__type-row">
            <BranchButton
              active={form.scenario === 'HARNESS'}
              onClick={() => switchScenario('HARNESS')}
              label={t('rsi.createDialog.typeHarness')}
            />
            <BranchButton
              active={isArtifact}
              onClick={() => switchScenario('ARTIFACT')}
              label={t('rsi.createDialog.typeArtifact')}
            />
          </div>
        </Field>

        {isArtifact && (
          <Field label={t('rsi.createDialog.artifactSubtypeLabel')}>
            <div className="rsi-create-dialog__type-row">
              <BranchButton
                active={form.artifactType === 'PAPER'}
                onClick={() => switchArtifactType('PAPER')}
                label={t('rsi.createDialog.subtypePaper')}
              />
              <BranchButton
                active={form.artifactType === 'PROGRAM'}
                onClick={() => switchArtifactType('PROGRAM')}
                label={t('rsi.createDialog.subtypeProgram')}
              />
              <BranchButton
                active={form.artifactType === 'PRESENTATION'}
                onClick={() => switchArtifactType('PRESENTATION')}
                label={t('rsi.createDialog.subtypePresentation')}
              />
            </div>
          </Field>
        )}

        <Field label={t('rsi.createDialog.optimizerModelLabel')}>
          <ModelSelect value={form.optimizer} onChange={(v) => update('optimizer', v)} />
          {showErrors && validationErrors.optimizer && <Err text={validationErrors.optimizer} />}
        </Field>

        {branch === 'PRESENTATION' && (
          <Field label="PPT 执行方式">
            <Select
              value={form.pptBackend}
              onChange={(value) => setForm((current) => ({ ...current, pptBackend: value as FormState['pptBackend'] }))}
              options={[
                { value: 'html', label: 'Jiuwen（默认）' },
                { value: 'relay_native', label: 'Relay 原生 PPT（需先启动 Relay）' },
              ]}
              disabled={submitting}
              aria-label="PPT 执行方式"
            />
          </Field>
        )}

        {branch === 'HARNESS' && (
          <Field label={t('rsi.createDialog.testerModelLabel')}>
            <ModelSelect value={form.tester} onChange={(v) => update('tester', v)} />
            {showErrors && validationErrors.tester && <Err text={validationErrors.tester} />}
          </Field>
        )}

        {branch === 'HARNESS' && (
          <Field label={t('rsi.createDialog.evaluationMethodLabel')}>
            <Select
              value={form.evaluationMethod}
              onChange={(v) => update('evaluationMethod', v)}
              options={[
                { value: 'agent', label: t('rsi.createDialog.evaluationMethodAgent') },
                {
                  value: 'script',
                  label: t('rsi.createDialog.evaluationMethodScript'),
                  disabled: true,
                  disabledReason: t('rsi.createDialog.evaluationMethodComingSoon'),
                },
              ]}
              aria-label={t('rsi.createDialog.evaluationMethodLabel')}
              disabled={submitting}
            />
          </Field>
        )}

        {branch === 'HARNESS' && (
          <Field
            label={t('rsi.createDialog.datasetLabel')}
            tip={t('rsi.createDialog.datasetTip')}
            tipAriaLabel={t('rsi.createDialog.datasetFieldTipTitle')}
            tipContent={
              <DatasetFieldTipContent
                title={t('rsi.createDialog.datasetFieldTipTitle')}
                content={RSI_DATASET_FIELD_SCHEMA}
              />
            }
          >
            <PathInput
              value={form.datasetFile}
              placeholder={t('rsi.createDialog.datasetPlaceholder')}
              onPick={() => pickPath('dataset')}
              icon="file"
            />
            {datasetValid && (
              <div className="rsi-create-dialog__dataset-result">
                {datasetValid.valid
                  ? datasetValid.count != null
                    ? t('rsi.createDialog.valid', { count: datasetValid.count })
                    : t('rsi.createDialog.sampleUnknown')
                  : t('rsi.createDialog.invalid')}
              </div>
            )}
            {showErrors && validationErrors.dataset && <Err text={validationErrors.dataset} />}
          </Field>
        )}

        {branch === 'PAPER' && (
          <>
            <Field label={t('rsi.createDialog.optimizationInstructionLabel')}>
              <textarea
                className="rsi-input"
                rows={4}
                value={form.optimizationInstruction}
                onChange={(e) => update('optimizationInstruction', e.target.value)}
                placeholder={t('rsi.createDialog.optimizationInstructionPlaceholder')}
              />
            </Field>
            <Field label={t('rsi.createDialog.paperLabel')}>
              <PathInput
                value={form.artifactPath}
                placeholder={t('rsi.createDialog.paperPlaceholder')}
                onPick={() => pickPath('artifact')}
              />
              {showErrors && validationErrors.paper && <Err text={validationErrors.paper} />}
            </Field>
            <Field
              label={t('rsi.createDialog.webProxyLabel')}
            >
              <Input
                value={form.webProxy}
                onChange={(value) => update('webProxy', value)}
                placeholder={t('rsi.createDialog.webProxyPlaceholder')}
                inputMode="url"
                autoComplete="off"
              />
              <div style={{ fontSize: 12, lineHeight: 1.5, marginTop: 5, color: 'var(--color-text-secondary)' }}>
                {t('rsi.createDialog.webProxyTip')}
              </div>
            </Field>
          </>
        )}

        {branch === 'PROGRAM' && (
          <>
            <Field label={t('rsi.createDialog.programLabel')}>
              <PathInput
                value={form.artifactPath}
                placeholder={t('rsi.createDialog.programPlaceholder')}
                onPick={() => pickPath('artifact')}
              />
              {showErrors && validationErrors.program && <Err text={validationErrors.program} />}
            </Field>
          </>
        )}

        {branch === 'PRESENTATION' && (
          <>
            <Field label={t('rsi.createDialog.presentationInstructionLabel')}>
              <textarea
                className="rsi-input"
                rows={4}
                value={form.optimizationInstruction}
                onChange={(e) => update('optimizationInstruction', e.target.value)}
                placeholder={t('rsi.createDialog.presentationInstructionPlaceholder')}
              />
            </Field>
            <Field label={t('rsi.createDialog.presentationPptxLabel')}>
              <PathInput
                value={form.artifactPath}
                placeholder={t('rsi.createDialog.presentationPptxPlaceholder')}
                onPick={() => pickPath('artifact')}
                onClear={() => update('artifactPath', '')}
                icon="file"
              />
              {showErrors && validationErrors.presentation && <Err text={validationErrors.presentation} />}
            </Field>
            <Field label={t('rsi.createDialog.presentationTemplateLabel')}>
              <input
                ref={templateInputRef}
                type="file"
                accept=".ppt,.pptx,.html,.htm"
                hidden
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0];
                  if (file) update('templateFile', file);
                  event.currentTarget.value = '';
                }}
              />
              <PathInput
                value={form.templateFile?.name ?? ''}
                placeholder={t('rsi.createDialog.presentationTemplatePlaceholder')}
                onPick={() => templateInputRef.current?.click()}
                onClear={() => update('templateFile', null)}
                icon="file"
              />
            </Field>
            <Field label={t('rsi.createDialog.presentationMaterialsLabel')}>
              <input
                ref={(input) => {
                  materialsInputRef.current = input;
                }}
                type="file"
                accept=".pdf,.docx,.pptx,.xlsx,.csv,.txt,.md,.png,.jpg,.jpeg,.webp"
                multiple
                hidden
                onChange={(event) => {
                  const files = Array.from(event.currentTarget.files ?? []);
                  event.currentTarget.value = '';
                  if (!files.length) return;
                  const error = materialFileError(files, t);
                  setMaterialError(error);
                  if (!error) update('materialFiles', files);
                }}
              />
              <PathInput
                value={materialsName}
                placeholder={t('rsi.createDialog.presentationMaterialsPlaceholder')}
                onPick={() => materialsInputRef.current?.click()}
                onClear={() => {
                  setMaterialError('');
                  update('materialFiles', []);
                }}
              />
              {materialError && <Err text={materialError} />}
            </Field>
          </>
        )}

        {showMaxIterations && (
          <Field label={t('rsi.createDialog.maxIterationsLabel')}>
            <Input
              type="number"
              inputMode="numeric"
              min={MIN_MAX_ITERATIONS}
              step={1}
              value={Number.isFinite(form.maxIterations) ? String(form.maxIterations) : ''}
              onChange={(value) => {
                const trimmed = value.trim();
                if (!trimmed) {
                  update('maxIterations', Number.NaN);
                  return;
                }
                const next = Number(trimmed);
                update('maxIterations', Number.isFinite(next) ? next : Number.NaN);
              }}
              invalid={showErrors && Boolean(validationErrors.maxIterations)}
              aria-label={t('rsi.createDialog.maxIterationsLabel')}
            />
            {showErrors && validationErrors.maxIterations && <Err text={validationErrors.maxIterations} />}
          </Field>
        )}

        {branch === 'PRESENTATION' && (
          <Field label={t('rsi.createDialog.maxRuntimeLabel')} tip={t('rsi.createDialog.maxRuntimeTip')}>
            <Input
              type="number"
              inputMode="decimal"
              min={MIN_MAX_RUNTIME_HOURS}
              max={MAX_MAX_RUNTIME_HOURS}
              step={0.1}
              value={Number.isFinite(form.maxRuntimeHours) ? String(form.maxRuntimeHours) : ''}
              onChange={(value) => {
                const trimmed = value.trim();
                if (!trimmed) {
                  update('maxRuntimeHours', Number.NaN);
                  return;
                }
                const next = Number(trimmed);
                update('maxRuntimeHours', Number.isFinite(next) ? next : Number.NaN);
              }}
              suffix={t('rsi.createDialog.maxRuntimeUnit')}
              invalid={showErrors && Boolean(validationErrors.maxRuntime)}
              aria-label={t('rsi.createDialog.maxRuntimeLabel')}
            />
            {showErrors && validationErrors.maxRuntime && <Err text={validationErrors.maxRuntime} />}
          </Field>
        )}

        {submitError && <Err text={submitError} />}

        <div className="rsi-create-dialog__actions">
          <button type="button" className="rsi-btn rsi-btn--ghost" onClick={onClose} disabled={submitting}>
            {t('rsi.createDialog.cancel')}
          </button>
          <button
            type="button"
            className="rsi-btn rsi-btn--primary rsi-create-dialog__submit"
            onClick={handleSubmit}
            disabled={submitting}
            aria-busy={submitting}
          >
            {submitting
              ? t('rsi.createDialog.submitting', { defaultValue: '创建中…' })
              : t('rsi.createDialog.submit')}
          </button>
        </div>
      </div>
    </dialog>
  );
}

function Field({
  label,
  tip,
  tipAriaLabel,
  tipContent,
  children,
}: {
  label: string;
  tip?: string;
  tipAriaLabel?: string;
  tipContent?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div style={{ marginBottom: 14 }}>
      <label style={{ display: 'block', fontSize: 13, marginBottom: 6, color: 'var(--color-text-primary)' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          {label}
          {tipContent ? (
            <FieldTip ariaLabel={tipAriaLabel ?? label}>{tipContent}</FieldTip>
          ) : tip ? (
            <span className="rsi-create-dialog__label-tip" title={tip} aria-label={tip}>
              <TipIcon className="w-3.5 h-3.5 shrink-0" />
            </span>
          ) : null}
        </span>
      </label>
      {children}
    </div>
  );
}

function FieldTip({ ariaLabel, children }: { ariaLabel: string; children: React.ReactNode }) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const closeTimerRef = useRef<number | null>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);

  const clearCloseTimer = useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  }, []);

  const openTip = useCallback(() => {
    clearCloseTimer();
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const panelWidth = 480;
    const panelHeight = Math.min(400, window.innerHeight - 24);
    const gap = 8;
    const left = Math.max(12, Math.min(rect.left, window.innerWidth - panelWidth - 12));
    const top =
      rect.bottom + gap + panelHeight <= window.innerHeight - 12
        ? rect.bottom + gap
        : Math.max(12, rect.top - panelHeight - gap);
    setPosition({ left, top });
    setOpen(true);
  }, [clearCloseTimer]);

  const closeTip = useCallback(() => setOpen(false), []);

  const scheduleClose = useCallback(() => {
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(closeTip, 160);
  }, [clearCloseTimer, closeTip]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (triggerRef.current?.contains(event.target as Node)) return;
      if (panelRef.current?.contains(event.target as Node)) return;
      closeTip();
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeTip();
    };
    const handleScroll = (event: Event) => {
      // 滚动弹层内部的 JSON 代码块时保持展示；只有外部页面滚动才关闭。
      if (panelRef.current?.contains(event.target as Node)) return;
      closeTip();
    };
    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    window.addEventListener('scroll', handleScroll, true);
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('scroll', handleScroll, true);
      clearCloseTimer();
    };
  }, [open, closeTip, clearCloseTimer]);

  return (
    <>
      <span className="rsi-create-dialog__label-tip-wrap">
        <button
          ref={triggerRef}
          type="button"
          className="rsi-create-dialog__label-tip"
          aria-label={ariaLabel}
          aria-expanded={open}
          onMouseEnter={openTip}
          onMouseLeave={scheduleClose}
          onFocus={openTip}
          onBlur={scheduleClose}
          onClick={(event) => {
            event.preventDefault();
            if (open) closeTip();
            else openTip();
          }}
        >
          <TipIcon className="w-3.5 h-3.5 shrink-0" />
        </button>
      </span>
      {open && position
        ? createPortal(
            <div
              ref={panelRef}
              className="rsi-create-dialog__rich-tip"
              role="tooltip"
              style={{ left: position.left, top: position.top }}
              onMouseEnter={clearCloseTimer}
              onMouseLeave={scheduleClose}
            >
              {children}
            </div>,
            triggerRef.current?.closest('dialog') ?? document.body
          )
        : null}
    </>
  );
}

function Err({ text }: { text: string }) {
  return <div style={{ fontSize: 12, marginTop: 4, color: 'var(--color-feedback-danger)' }}>{text}</div>;
}

function BranchButton({ active, onClick, label }: { active: boolean; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      className={`rsi-create-dialog__branch-btn${active ? ' rsi-create-dialog__branch-btn--active' : ''}`}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

function PathInput({
  value,
  placeholder,
  onPick,
  onClear,
  icon = 'folder',
}: {
  value: string;
  placeholder: string;
  onPick: () => void;
  onClear?: () => void;
  icon?: 'file' | 'folder';
}) {
  const { t } = useTranslation();
  const showClear = Boolean(onClear && value.trim());
  return (
    <div className={'rsi-create-dialog__path-input' + (showClear ? ' rsi-create-dialog__path-input--clearable' : '')}>
      <Input value={value} readOnly placeholder={placeholder} />
      {showClear ? (
        <button
          type="button"
          className="rsi-create-dialog__path-btn rsi-create-dialog__path-btn--clear"
          onClick={onClear}
          aria-label={t('rsi.createDialog.clearPath', { defaultValue: '清除' })}
          title={t('rsi.createDialog.clearPath', { defaultValue: '清除' })}
        >
          <svg
            viewBox="0 0 24 24"
            width="14"
            height="14"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.8}
            aria-hidden="true"
          >
            <path strokeLinecap="round" strokeLinejoin="round" d="M6 6l12 12M18 6L6 18" />
          </svg>
        </button>
      ) : null}
      <button type="button" className="rsi-create-dialog__path-btn" onClick={onPick} aria-label="browse">
        {icon === 'file' ? (
          <svg
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            aria-hidden="true"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M15.5 3H8a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7.5L15.5 3z"
            />
            <path strokeLinecap="round" strokeLinejoin="round" d="M15 3v5h5" />
          </svg>
        ) : (
          <svg
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            aria-hidden="true"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"
            />
          </svg>
        )}
      </button>
    </div>
  );
}

function ModelSelect({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const { t } = useTranslation();
  const availableModels = useSessionStore((s) => s.availableModels);

  const isFree = (m: ModelEntry) => 'is_free' in m && m.is_free === true;
  // 免费模型由网关按会话注入凭据，RSI 实验配置无法持久化保存，这里不展示。
  const configuredModels = availableModels.filter((m) => !isFree(m));

  // 10 侧 ui/Select 为原生 <select>：选项只支持纯文本（无图标/徽标/分组头）。
  // 原生 select 在 value='' 且无空值选项时会直接显示首项（看似已选、实未选中），
  // 补一个空值占位项对齐 dev 自定义下拉的占位行为。
  const options = [
    { value: '', label: t('rsi.createDialog.modelPlaceholder') },
    ...configuredModels.map((m) => ({
      value: m.model_name,
      label: m.alias || m.model_name,
    })),
  ];

  return (
    <Select
      value={value}
      onChange={onChange}
      options={options}
      aria-label={t('rsi.createDialog.modelPlaceholder')}
    />
  );
}

