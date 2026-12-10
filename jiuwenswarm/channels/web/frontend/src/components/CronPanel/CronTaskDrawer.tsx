import { useRef, useState, ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { X, Pencil } from 'lucide-react';
import { deriveDrawerCanSubmit } from './drawerSubmitGuard';
import ScheduleEditor from './ScheduleEditor';
import ModelPicker from '../ModelPicker';
import ModeSelector from './ModeSelector';
import DatePicker from './DatePicker';
import SimpleSelect from './SimpleSelect';
import TemplateClusterIcon from './TemplateClusterIcon';
import { validateCronExpr } from './cronExprValidation';
import { normalizeWakeOffsetSeconds } from './cronWakeOffset';
import { isTimeoutSecondsInValidRange } from './cronTimeout';
import { cronExprToSchedule, isOnceScheduleExpired } from './scheduleConvert';
import { TIMEZONE_OPTIONS, CRON_TIMEOUT_MIN_SECONDS, CRON_TIMEOUT_MAX_SECONDS } from './constants';
import { isDefaultLikeProject } from './cronProjectDisplay';
import { modelNameForSelection, resolveCronDefaultHint } from './cronModelSelection';
import type { CronTaskUI, CronTemplateUI } from '../../types/cron';
import type { ProjectInfo, WorkMode } from '../../features/workspace/projectTypes';
import { getProjectDisplayName } from '../../stores/workspaceStore';
import { isEnterprise } from '../../edition';
import { useSessionStore } from '../../stores/sessionStore';
import type { AgentMode, ModelSelection } from '../../types';
import '../ChatPanel/ChatPanel.css';

export { isDefaultLikeProject } from './cronProjectDisplay';

// "生效周期"依赖后端 effective_from/effective_until（见 backend-requests.md 需求3），目前后端还
// 没有这个概念，选了也不下发。之前的方案是保留字段但标注"即将上线"，用户后来觉得不如先整个隐藏，
// 等后端接口交付后再打开——代码/state（`CronTaskFormValue.effectiveDate`）都保留，不用重写
const CRON_EFFECTIVE_DATE_UI_ENABLED = false;

// 名称/描述最大长度：需与后端 gateway/cron/models.py 里的
// CRON_JOB_NAME_MAX_LENGTH / CRON_JOB_DESCRIPTION_MAX_LENGTH 保持一致，
// 前端负责提前拦截+提示，后端负责兜底校验（防止绕过前端直接调 API/MCP 工具）。
const CRON_NAME_MAX_LENGTH = 64;
const CRON_DESCRIPTION_MAX_LENGTH = 500;

export interface CronTaskFormValue {
  name: string;
  projectDir: string | null; // 仅创建/模板创建模式使用；编辑模式不展示项目字段，不参与提交
  // 与 projectDir 配套的 project_id，下拉框选中时一并反查写入（见 projectOptions/onChange）。
  // 后端 controller.py resolve_cron_project_binding 优先信任显式 project_id，其次才按
  // project_dir 反查可见项目——只传 project_dir 会多走一层查找，带上 projectId 更直接、更可靠
  // （与会话内 cron_create_job 工具调用那条链路天然自带 project_id 的行为对齐）。
  projectId: string | null;
  // 与 projectId 配套的 work_mode（AgentOS 多用户下 Gateway 不再本地反查项目表，
  // work_mode 需由前端随 project_id 一并下发；见 index.tsx handleCreateSubmit）。
  workMode: WorkMode | null;
  modelName: string | null;
  // 稳定模型选择（model_id），与 modelName 一起提交：执行会话按它直接定位模型。
  // 只靠 model_name 的旧链路在目录里出现重名模型（多条目同 model_name）时，
  // 执行侧反查会报 "ambiguous legacy model name" 导致任务秒败、无任何输出。
  modelSelection: ModelSelection | null;
  description: string;
  /** 执行模式：单Agent('agent')/集群('team')，下发到后端 CronJob.mode（见 index.tsx handleCreateSubmit/handleEditSubmit） */
  mode: AgentMode;
  targets: string; // 推送频道，对应后端 CronJob.targets
  cronExpr: string;
  /** 提前唤醒秒数，对应后端 CronJob.wake_offset_seconds；0 表示到点执行 */
  wakeOffsetSeconds: number;
  /** 执行超时秒数，对应后端 CronJob.timeout_seconds；null 表示用后端默认 3600 */
  timeoutSeconds: number | null;
  timezone: string;
  effectiveDate: string | null; // 【backend-requests.md #3】仅前端展示，不下发
  enabled: boolean;
}

function emptyForm(): CronTaskFormValue {
  return {
    name: '',
    projectDir: null,
    projectId: null,
    workMode: null,
    modelName: null,
    modelSelection: null,
    description: '',
    mode: 'agent',
    targets: 'web',
    cronExpr: '',
    wakeOffsetSeconds: 0,
    timeoutSeconds: null,
    timezone: 'Asia/Shanghai',
    effectiveDate: null,
    enabled: true,
  };
}

export function jobToForm(job: CronTaskUI): CronTaskFormValue {
  return {
    name: job.name,
    projectDir: null,
    projectId: null,
    workMode: null,
    modelName: job.modelName,
    modelSelection: job.modelSelection,
    description: job.description,
    mode: job.mode,
    targets: job.deliveryChannel,
    cronExpr: job.cronExpr,
    wakeOffsetSeconds: normalizeWakeOffsetSeconds(job.wakeOffsetSeconds),
    timeoutSeconds: job.timeoutSeconds ?? null,
    timezone: job.timezone,
    effectiveDate: null,
    enabled: job.enabled,
  };
}

export function templateToForm(tpl: CronTemplateUI, title: string, description: string): CronTaskFormValue {
  return {
    name: title,
    projectDir: null,
    projectId: null,
    workMode: null,
    modelName: null,
    modelSelection: null,
    description,
    mode: 'agent',
    targets: 'web',
    cronExpr: tpl.cronExpr,
    wakeOffsetSeconds: 0,
    timeoutSeconds: null,
    timezone: 'Asia/Shanghai',
    effectiveDate: null,
    enabled: true,
  };
}

interface CronTaskDrawerProps {
  mode: 'create' | 'edit' | 'template';
  initial?: CronTaskFormValue;
  projects: ProjectInfo[];
  targetOptions: { value: string; label: string; disabled?: boolean }[];
  onClose: () => void;
  onSubmit: (value: CronTaskFormValue) => void;
  /** 提交中标记：请求在途时禁用"确认"，防止慢响应窗口内重复点击发出第二个请求（对齐 HeartbeatTaskDrawer） */
  submitting?: boolean;
  onSwitchToManual?: () => void;
  onSwitchToTemplate?: () => void;
}

const fieldClass =
  'w-full rounded-md border-input bg-card px-3 py-1.5 text-sm text-text outline-none disabled:cursor-not-allowed disabled:opacity-50';

// 后端存在两条"默认项目"记录（project_id 分别为 'default'/'default_code'，对应普通/代码工作模式），
// 二者 project_dir 均为空串，与"未选项目"状态的 value（也是空串）完全相同，SimpleSelect 无法区分
// "选中了默认项目"和"没选任何项目"，总会显示"默认项目"，与任务列表里未选项目显示"-"不一致（bug009）。
// 这里索性把所有默认类项目都从下拉框选项里过滤掉——下拉框只保留 project_dir 为非空绝对路径的真实项目，
// 不选时 SimpleSelect 找不到匹配项，走 placeholder 显示"-"，与列表里的"未选项目"语义保持一致。
function filterNonDefaultProjects(projects: ProjectInfo[]): ProjectInfo[] {
  return projects.filter((p) => !isDefaultLikeProject(p));
}

interface FormTextFieldProps {
  label: ReactNode;
  labelTestId: string;
  currentLength: number;
  maxLength: number;
  maxLengthHint?: string;
  headerContent?: ReactNode;
  renderInput: () => ReactNode;
}

function FormTextField({
  label,
  labelTestId,
  currentLength,
  maxLength,
  maxLengthHint,
  headerContent,
  renderInput,
}: FormTextFieldProps) {
  const overLimit = currentLength >= maxLength;
  return (
    <div>
      {headerContent && (
        <div className="mb-2 flex items-center justify-between gap-2 leading-[22px]">
          <label className="form-label" data-testid={labelTestId}>
            {label}
          </label>
          {headerContent}
        </div>
      )}
      {!headerContent && (
        <label className="mb-2 form-label" data-testid={labelTestId}>
          {label}
        </label>
      )}
      {renderInput()}
      {overLimit && maxLengthHint && <p className="mt-1 text-xs text-danger">{maxLengthHint}</p>}
    </div>
  );
}

export default function CronTaskDrawer({
  mode,
  initial,
  projects,
  targetOptions,
  onClose,
  onSubmit,
  submitting = false,
  onSwitchToManual,
  onSwitchToTemplate,
}: CronTaskDrawerProps) {
  const { t } = useTranslation();
  const [form, setForm] = useState<CronTaskFormValue>(initial ?? emptyForm());
  const models = useSessionStore((state) => state.chatAvailableModels);
  const modelsLoaded = useSessionStore((state) => state.modelsLoaded);
  const defaultModelName = useSessionStore((state) => state.defaultModelName);
  // 任务未存模型（新建/模板创建未选，或编辑一个本就未下发模型的任务）时，在
  // picker 下方展示任务触发时实际执行的默认模型说明。仅提示、不写 form：
  // 提交值保持不携带任何模型字段，「新建任务不借用聊天默认模型」的产品约束
  // （!5666）不变。任务存了模型时 form 非空，提示自然消失（模型被删的旧任务
  // 由既有 unavailable 提示接管）。清单加载完成（modelsLoaded）后才判定，
  // 避免加载中把空目录误报成「未检测到可用模型」。
  const defaultModelHint =
    modelsLoaded && !form.modelName && !form.modelSelection
      ? resolveCronDefaultHint(models, defaultModelName)
      : null;
  // 有稳定选择按 model_id 核对（重名模型也能正确判定可用性）；旧数据退回名字核对
  const modelUnavailable = modelsLoaded && (form.modelSelection
    ? !models.some((model) => model.model_id === form.modelSelection?.id)
    : Boolean(form.modelName) && !models.some((model) => model.model_name === form.modelName));
  // 修复"在名称/描述输入框里选中文字、拖动选区移出抽屉后松开鼠标，抽屉被误关"：
  // 该手势的 mousedown 在抽屉内、mouseup 在遮罩上，浏览器会把产生的 click 派发到
  // 两者的最近公共祖先（即遮罩层本身），click 不经过抽屉冒泡，抽屉上的
  // stopPropagation 拦不住，遮罩的 onClick 便会直接关闭抽屉。因此记录按下起点，
  // 只有"按下与松开都落在遮罩自身"（一次真正的点空白关闭）才执行 onClose。
  const pressedOnOverlayRef = useRef(false);

  const handleModeChange = (nextMode: AgentMode) => {
    setForm((current) => ({ ...current, mode: nextMode }));
  };

  const submittedForm = form;

  const title =
    mode === 'edit'
      ? t('cron.drawer.titleEdit')
      : mode === 'template'
        ? t('cron.drawer.titleTemplate')
        : t('cron.drawer.titleCreate');

  // 显式加一条 value 为空串的"-"选项，代表"未选项目"，放在真实项目列表最后面（列表顺序：
  // 真实项目在前，"-"清空项在最后）。SimpleSelect 按 value 严格匹配，真实项目的 project_dir
  // 都是非空绝对路径，不会跟这条空串选项冲突；选中它后 onChange('') -> setForm({ ...form,
  // projectDir: '' || null }) 归一成 null，与"未选"语义一致。这样用户选了真实项目后，
  // 还能通过下拉框自己改回"未选"状态，不用关闭重开抽屉。
  const projectOptions = [
    ...filterNonDefaultProjects(projects).map((p) => ({ value: p.project_dir, label: getProjectDisplayName(p) })),
    { value: '', label: t('cron.drawer.placeholderProject') ?? '-' },
  ];
  const timezoneOptions = TIMEZONE_OPTIONS.map((tz) => ({ value: tz, label: tz }));

  // 必填项缺失时，收集清单用来在"确定"按钮旁给出具体提示（而不是只让按钮变灰、不说原因）
  const missingFieldLabels: string[] = [];
  if (!form.name.trim()) missingFieldLabels.push(t('cron.drawer.fieldName'));
  if (!form.description.trim()) missingFieldLabels.push(t('cron.drawer.fieldDescription'));
  if (!form.cronExpr.trim() || !validateCronExpr(form.cronExpr).valid)
    missingFieldLabels.push(t('cron.schedule.title'));

  // "单次"排班选的日期时间已经过去：字段本身不是"没填"，属于另一类校验失败，
  // 单独提示（而不是塞进"还需要填写"的缺失字段列表里，语义对不上）
  const parsedSchedule = form.cronExpr.trim() ? cronExprToSchedule(form.cronExpr) : null;
  const scheduleAlreadyExpired = parsedSchedule ? isOnceScheduleExpired(parsedSchedule, form.timezone) : false;
  // 执行超时越界（非空且 <60 或 >259200）：同样属于"已填但非法"，单独提示并禁用提交，
  // 而不是塞进"还需要填写"的缺失字段列表（语义对不上）。范围判定唯一来源 isTimeoutSecondsInValidRange
  // （cronTimeout.ts），与 ScheduleEditor 的输入框即时红字提示共用，避免值原样下发到后端才被拒绝。
  const timeoutRangeInvalid = form.timeoutSeconds != null && !isTimeoutSecondsInValidRange(form.timeoutSeconds);
  const canSubmit =
    deriveDrawerCanSubmit(missingFieldLabels, scheduleAlreadyExpired, submitting) && !timeoutRangeInvalid;
  const missingFieldsHint =
    missingFieldLabels.length > 0
      ? t('cron.drawer.missingFieldsHint', { fields: missingFieldLabels.join(t('cron.schedule.listSeparator')) })
      : scheduleAlreadyExpired
        ? t('cron.drawer.scheduleAlreadyExpiredHint')
        : timeoutRangeInvalid
          ? t('cron.schedule.timeoutRangeError', {
              min: CRON_TIMEOUT_MIN_SECONDS,
              max: CRON_TIMEOUT_MAX_SECONDS,
            })
          : undefined;
  interface SelectFieldConfig {
    testId: string;
    label: string;
    labelTestId: string;
    value: string;
    options: { value: string; label: string; disabled?: boolean }[];
    onChange: (v: string) => void;
    placeholder?: string;
    disabled?: boolean;
    condition?: boolean;
  }

  const selectFields: SelectFieldConfig[] = [
    {
      testId: 'cron-simple-select-2',
      label: t('cron.drawer.fieldProject'),
      labelTestId: 'cron-drawer-project-label',
      value: form.projectDir ?? '',
      options: projectOptions,
      placeholder: t('cron.drawer.placeholderProject') ?? undefined,
      onChange: (v) => {
        // 按 project_dir 反查出对应的 project_id + work_mode 一并写入表单，
        // 提交时一起下发（见 CronTaskFormValue.projectId/workMode 注释）
        const matched = v ? filterNonDefaultProjects(projects).find((p) => p.project_dir === v) : undefined;
        setForm({
          ...form,
          projectDir: v || null,
          projectId: matched?.project_id ?? null,
          workMode: matched?.work_mode ?? null,
        });
      },
      condition: !isEnterprise() && mode !== 'edit',
    },
    {
      testId: 'cron-simple-select-3',
      label: t('cron.drawer.fieldChannel'),
      labelTestId: 'cron-drawer-channel-label',
      value: form.targets,
      options: targetOptions,
      onChange: (v) => setForm({ ...form, targets: v }),
    },
    {
      testId: 'cron-simple-select-4',
      label: t('cron.drawer.fieldTimezone'),
      labelTestId: 'cron-drawer-timezone-label',
      value: form.timezone,
      options: timezoneOptions,
      onChange: (v) => setForm({ ...form, timezone: v }),
    },
  ];

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-overlay-cron-drawer"
      data-testid="cron-drawer-overlay"
      onMouseDown={(e) => {
        // 只有按下时起点就在遮罩自身（而非从抽屉内部元素冒泡上来）才记为"点空白"，
        // 输入框内按下拖选文字移出抽屉松开的场景不会置位，click 时便不会误关
        pressedOnOverlayRef.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (pressedOnOverlayRef.current && e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        className="relative flex h-full w-[560px] flex-col bg-card/100 p-6 shadow-xl animate-slide-in-right"
        data-testid="cron-drawer"
        data-variant={mode}
        onClick={(e) => e.stopPropagation()}
      >
        {/* ── Header ──────────────────────────────────────────── */}
        <div className="mb-8 flex shrink-0 items-center justify-between">
          <h3 className="text-lg font-bold text-text-strong" data-testid="cron-drawer-title" data-variant={mode}>
            {title}
          </h3>
          <div className="flex items-center gap-6">
            {mode === 'template' && onSwitchToManual && (
              <button
                type="button"
                onClick={onSwitchToManual}
                data-testid="cron-drawer-switch-to-manual-btn"
                className="flex items-center gap-1 text-sm text-text hover:opacity-70"
              >
                <Pencil size={14} /> {t('cron.drawer.switchToManual')}
              </button>
            )}
            {mode === 'create' && onSwitchToTemplate && (
              <button
                type="button"
                onClick={onSwitchToTemplate}
                data-testid="cron-drawer-switch-to-template-btn"
                className="flex items-center gap-1 text-sm text-text hover:opacity-70"
              >
                <TemplateClusterIcon size={14} /> {t('cron.drawer.switchToTemplate')}
              </button>
            )}
            <button onClick={onClose} data-testid="cron-drawer-close-btn" className="text-text hover:text-text-muted">
              <X size={18} />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto">
          {/* ── Form body ───────────────────────────────────────── */}
          <div className="flex flex-col gap-5">
            {/* Name */}
            <FormTextField
              label={t('cron.drawer.fieldName')}
              labelTestId="cron-drawer-name-label"
              currentLength={form.name.length}
              maxLength={CRON_NAME_MAX_LENGTH}
              maxLengthHint={t('cron.drawer.maxLengthReachedHint', { max: CRON_NAME_MAX_LENGTH })}
              headerContent={
                <span
                  data-testid="cron-drawer-name-counter"
                  className={`shrink-0 text-xs ${form.name.length >= CRON_NAME_MAX_LENGTH ? 'text-danger' : 'text-text-muted'}`}
                >
                  {t('cron.drawer.charCount', { count: form.name.length, max: CRON_NAME_MAX_LENGTH })}
                </span>
              }
              renderInput={() => (
                <input
                  type="text"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder={t('cron.drawer.placeholderInput') ?? undefined}
                  maxLength={CRON_NAME_MAX_LENGTH}
                  data-testid="cron-drawer-name-input"
                  className={fieldClass}
                />
              )}
            />

            {/* Select fields: project (create/template), channel, timezone */}
            {selectFields
              .filter((f) => f.condition !== false)
              .map((field) => (
                <div key={field.testId} data-testid={field.testId}>
                  <label className="mb-2 form-label" data-testid={field.labelTestId}>
                    {field.label}
                  </label>
                  <SimpleSelect
                    value={field.value}
                    onChange={field.onChange}
                    options={field.options}
                    placeholder={field.placeholder}
                    disabled={field.disabled}
                  />
                </div>
              ))}

            {/* Description */}
            <FormTextField
              label={t('cron.drawer.fieldDescription')}
              labelTestId="cron-drawer-description-label"
              currentLength={form.description.length}
              maxLength={CRON_DESCRIPTION_MAX_LENGTH}
              maxLengthHint={t('cron.drawer.maxLengthReachedHint', { max: CRON_DESCRIPTION_MAX_LENGTH })}
              headerContent={
                <span
                  data-testid="cron-drawer-description-counter"
                  className={`shrink-0 text-xs ${form.description.length >= CRON_DESCRIPTION_MAX_LENGTH ? 'text-danger' : 'text-text-muted'}`}
                >
                  {t('cron.drawer.charCount', { count: form.description.length, max: CRON_DESCRIPTION_MAX_LENGTH })}
                </span>
              }
              renderInput={() => (
                <div className={`${fieldClass} flex flex-col gap-2 p-0`} data-testid="cron-drawer-description-field">
                  <textarea
                    value={form.description}
                    onChange={(e) => setForm({ ...form, description: e.target.value })}
                    placeholder={t('cron.drawer.placeholderInput') ?? undefined}
                    rows={4}
                    maxLength={CRON_DESCRIPTION_MAX_LENGTH}
                    data-testid="cron-drawer-description-input"
                    className="w-full resize-none border-0 bg-transparent py-1.5 text-sm text-text outline-none placeholder:text-text-muted disabled:cursor-not-allowed disabled:opacity-50"
                  />
                  <div
                    className="cron-drawer-mode-model-row flex items-center gap-4 border-border/60"
                    data-testid="cron-drawer-mode-model-row"
                  >
                    <ModeSelector value={form.mode} onChange={handleModeChange} />
                    <ModelPicker
                      testIdPrefix="cron-model-picker"
                      value={form.modelName}
                      onChange={(modelName) => setForm({ ...form, modelSelection: null, modelName })}
                      selection={form.modelSelection}
                      onSelectionChange={(modelSelection) => {
                        // 稳定选择与展示名同源：按 model_id 反查展示名（重名目录下
                        // 也能拿到选中条目的名字），payload 继续携带 model_name
                        // 兼容列表展示与旧执行链路
                        const matchedName = modelNameForSelection(models, modelSelection);
                        setForm({ ...form, modelSelection, modelName: matchedName });
                      }}
                      includeModelGroups={false}
                      excludeFreeModels={isEnterprise()}
                    />
                  </div>
                  {defaultModelHint && (
                    <p
                      className={`min-w-0 break-words text-xs ${defaultModelHint.kind === 'empty' ? 'text-warn' : 'text-text-muted'}`}
                      role="status"
                      data-testid="cron-drawer-model-default-hint"
                      data-kind={defaultModelHint.kind}
                    >
                      {defaultModelHint.kind === 'named'
                        ? t('cron.drawer.modelDefaultHintNamed', { model: defaultModelHint.modelName })
                        : defaultModelHint.kind === 'generic'
                          ? t('cron.drawer.modelDefaultHintGeneric')
                          : t('cron.drawer.modelDefaultHintEmpty')}
                    </p>
                  )}
                  {modelUnavailable && (
                    <p
                      className="min-w-0 break-words text-xs text-warn"
                      role="status"
                      data-testid="cron-drawer-model-unavailable-hint"
                    >
                      {t('cron.drawer.modelUnavailable', { model: form.modelName })}
                    </p>
                  )}
                </div>
              )}
            />

            {/* Schedule */}
            <ScheduleEditor
              value={form.cronExpr}
              onChange={(cronExpr) => setForm({ ...form, cronExpr })}
              timezone={form.timezone}
              wakeOffsetSeconds={form.wakeOffsetSeconds}
              onWakeOffsetSecondsChange={(wakeOffsetSeconds) => setForm({ ...form, wakeOffsetSeconds })}
              timeoutSeconds={form.timeoutSeconds}
              onTimeoutSecondsChange={(timeoutSeconds) => setForm({ ...form, timeoutSeconds })}
            />

            {/* Effective date (currently hidden, see CRON_EFFECTIVE_DATE_UI_ENABLED) */}
            {CRON_EFFECTIVE_DATE_UI_ENABLED && (
              <div data-testid="cron-date-picker-1">
                <label className="mb-2 form-label">{t('cron.drawer.fieldEffectiveDate')}</label>
                <DatePicker
                  value={form.effectiveDate ?? ''}
                  onChange={(v) => setForm({ ...form, effectiveDate: v || null })}
                  placeholder={t('cron.drawer.placeholderEffectiveDate') ?? undefined}
                />
                <p className="mt-1 text-xs text-text-muted">{t('cron.drawer.effectiveDateComingSoon')}</p>
              </div>
            )}

            {/* Enabled toggle */}
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setForm({ ...form, enabled: !form.enabled })}
                data-testid="cron-drawer-enabled-toggle"
                data-variant={form.enabled ? 'enabled' : 'disabled'}
                className={`inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${form.enabled ? 'bg-accent' : 'bg-border-strong'}`}
              >
                <span
                  className={`inline-block h-4 w-4 transform rounded-full bg-card transition-transform ${form.enabled ? 'translate-x-6' : 'translate-x-1'}`}
                />
              </button>
              <span
                className="text-sm text-text"
                data-testid="cron-drawer-enabled-label"
                data-variant={form.enabled ? 'enabled' : 'disabled'}
              >
                {form.enabled ? t('cron.status.enabled') : t('cron.status.disabled')}
              </span>
            </div>
          </div>
        </div>

        {/* ── Footer: actions ─────────────────────────────────── */}
        <div className="mt-4 flex shrink-0 flex-col items-end gap-2">
          <div className="flex justify-center gap-3">
            {/* title 挂在按钮外层这个非 disabled 的 span 上，而不是挂在 disabled 的 <button> 本身——
                主流浏览器（Chromium/Firefox）对 disabled 的原生表单控件不派发 hover 事件，title
                tooltip 因此根本不会弹出，之前的实现导致"按钮置灰但怎么悬停都没有提示"
                （见 2026-07-23 bugfix，bug002）。这里额外在按钮下方常驻展示同一段文案作为主要
                提示渠道，span 上的 title 只是锦上添花的 hover 备份。 */}
            <span title={missingFieldsHint}>
              <button
                onClick={() => onSubmit(submittedForm)}
                disabled={!canSubmit}
                data-testid="cron-drawer-submit-btn"
                className="rounded-full bg-cron-action px-10 py-1.5 text-sm font-bold text-cron-action-foreground hover:bg-cron-action-hover disabled:opacity-50"
              >
                {t('cron.actions.confirm')}
              </button>
            </span>
            <button
              onClick={onClose}
              data-testid="cron-drawer-cancel-btn"
              className="rounded-full border border-border bg-card px-10 py-1.5 text-sm font-bold text-text hover:bg-bg-hover"
            >
              {t('common.cancel')}
            </button>
          </div>
          {missingFieldsHint && (
            <p className="text-xs text-danger" data-testid="cron-drawer-missing-hint">
              {missingFieldsHint}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
