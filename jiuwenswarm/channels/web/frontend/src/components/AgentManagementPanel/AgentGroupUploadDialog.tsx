import { createPortal } from 'react-dom';
import { useCallback, useEffect, useRef, useState, type ChangeEvent } from 'react';
import { FileArchive, Info, Loader2, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import UpFileIcon from '../../assets/upFile.svg?react';
import {
  DESKTOP_DIRECTORY_DROP_REJECTED_EVENT,
  DESKTOP_FILE_DRAG_EVENT,
  DESKTOP_VIRTUAL_FILE_DROP_REJECTED_EVENT,
  registerDesktopLocalFilesConsumer,
  selectLocalFiles,
  type LocalFilePick,
} from '../../features/workspace/localFilePicker';
import { isAgentGroupUploadFilename, isAgentUploadFilename } from '../../features/agentManagement';
import { assetIssueKey, discardAssetPackage, stageLocalAssetPackage, uploadAssetPackage } from '../../features/assetTransfer';
import { useDesktopLocalFilePickerReady } from '../../hooks';
import { useDialogFocusTrap } from '../ui';

type AgentGroupUploadDialogProps = {
  initialKind?: 'agent' | 'group';
  error?: string | null;
  onCancel: () => void;
  onConfirm: (path: string, kind: 'agent' | 'group') => void | Promise<void>;
};

const DROP_ACCEPT_WINDOW_MS = 1200;

function formatFileSize(bytes: number): string {
  if (bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  // 取整后再判断是否进位：1048575B 按 KB 取一位小数是 1024.0，应显示为 1.0 MB。
  const rounded = Number((bytes / Math.pow(1024, index)).toFixed(1));
  if (index < units.length - 1 && rounded >= 1024) index += 1;
  const size = bytes / Math.pow(1024, index);
  return `${size.toFixed(index === 0 ? 0 : 1)} ${units[index]}`;
}

function pickFromDroppedFile(file: File & { path?: string }): LocalFilePick | undefined {
  const path = typeof file.path === 'string' ? file.path.trim() : '';
  if (!path) return undefined;
  return {
    path,
    filename: file.name,
    size: file.size,
    mime_type: file.type || 'application/octet-stream',
    kind: 'document',
  };
}

export function DefinitionUploadDialog({
  initialKind = 'group',
  error,
  onCancel,
  onConfirm,
}: AgentGroupUploadDialogProps) {
  const { t } = useTranslation();
  const [kind, setKind] = useState<'agent' | 'group'>(initialKind);
  const [filePick, setFilePick] = useState<LocalFilePick | null>(null);
  // 纯浏览器环境选中的 File：确认时先经统一 upload-temp 换成暂存路径，再走既有导入链。
  const [browserFile, setBrowserFile] = useState<File | null>(null);
  const [pickerError, setPickerError] = useState<string | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const desktopReady = useDesktopLocalFilePickerReady();
  const dialogRef = useRef<HTMLElement>(null);
  const browserInputRef = useRef<HTMLInputElement>(null);
  const dropAcceptUntilRef = useRef(0);
  const lastDropIdRef = useRef<string | null>(null);

  const acceptPick = useCallback(
    (pick: LocalFilePick | undefined) => {
      if (!pick) return;
      const valid = kind === 'group' ? isAgentGroupUploadFilename(pick.filename) : isAgentUploadFilename(pick.filename);
      if (!valid) {
        setFilePick(null);
        setBrowserFile(null);
        setPickerError(
          t(
            kind === 'group'
              ? 'agentManagement.group.form.uploadInvalidType'
              : 'agentManagement.form.uploadInvalidType',
          ),
        );
        return;
      }
      // 桌面路径选中必须清掉残留的浏览器 File：desktopReady 可能在弹窗存活期
      // 由 false 翻转为 true，否则确认时 browserFile 分支优先，误传旧文件。
      setPickerError(null);
      setBrowserFile(null);
      setFilePick(pick);
    },
    [kind, t],
  );

  // 两通道统一只收 .zip：统一资产包契约限定（服务端 upload_http.py /
  // assets.stage_local / assets.import 同一判定）。filePick.path 置空作浏览器
  // 态哨兵，展示与确认按钮复用 filePick，实际暂存路径在确认时换取。
  const acceptBrowserFile = (file: File) => {
    if (!file.name.toLowerCase().endsWith('.zip')) {
      setFilePick(null);
      setBrowserFile(null);
      setPickerError(t('agentManagement.form.webUploadInvalidType'));
      return;
    }
    setPickerError(null);
    setBrowserFile(file);
    setFilePick({
      path: '',
      filename: file.name,
      size: file.size,
      mime_type: file.type || 'application/octet-stream',
      kind: 'document',
    });
  };

  const handleKindChange = (nextKind: 'agent' | 'group') => {
    setKind(nextKind);
    setFilePick(null);
    setBrowserFile(null);
    setPickerError(null);
  };

  const handleBrowse = async () => {
    if (browsing || submitting || filePick) return;
    if (!desktopReady) {
      // 纯浏览器环境：走隐藏的 <input type="file">，不依赖桌面选择器桥。
      browserInputRef.current?.click();
      return;
    }
    setBrowsing(true);
    try {
      const result = await selectLocalFiles(false);
      if (result.ok) acceptPick(result.files[0]);
      else if (result.reason === 'unsupported') setPickerError(t('agentManagement.form.uploadPickerUnsupported'));
      else if (result.reason === 'failed')
        setPickerError(result.message || t('agentManagement.form.uploadPickerFailed'));
    } finally {
      setBrowsing(false);
    }
  };

  const handleBrowserFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    // 清空 value，保证移除后再次选择同一文件也能触发 change。
    event.target.value = '';
    if (file) acceptBrowserFile(file);
  };

  useEffect(() => {
    if (!desktopReady) return undefined;
    const unregister = registerDesktopLocalFilesConsumer((detail, files) => {
      if (detail?.source && detail.source !== 'drop') return;
      if (!files.length) return;
      const dropId = typeof detail?.dropId === 'string' ? detail.dropId : null;
      if (dropId && lastDropIdRef.current === dropId) return;
      const hasCoordinates = typeof detail?.clientX === 'number' && typeof detail?.clientY === 'number';
      const inDropZone = hasCoordinates
        ? Boolean(
            document
              .elementFromPoint(detail.clientX as number, detail.clientY as number)
              ?.closest('.agent-management-upload-picker'),
          )
        : false;
      const trusted = detail?.trusted === true;
      const acceptByTime = Date.now() <= dropAcceptUntilRef.current;
      if (!trusted && !acceptByTime && !inDropZone) return;
      if (dropId) lastDropIdRef.current = dropId;
      setDragActive(false);
      acceptPick(files[0]);
    });
    return unregister;
  }, [acceptPick, desktopReady]);

  useEffect(() => {
    const onFileDrag = (event: Event) => {
      const active = Boolean((event as CustomEvent<{ active?: boolean }>).detail?.active);
      if (active) dropAcceptUntilRef.current = Date.now() + DROP_ACCEPT_WINDOW_MS;
    };
    window.addEventListener(DESKTOP_FILE_DRAG_EVENT, onFileDrag as EventListener);
    return () => window.removeEventListener(DESKTOP_FILE_DRAG_EVENT, onFileDrag as EventListener);
  }, []);

  useEffect(() => {
    const rejectDirectory = () => {
      setDragActive(false);
      setFilePick(null);
      setPickerError(t('agentManagement.form.uploadDirectoryUnsupported'));
    };
    window.addEventListener(DESKTOP_DIRECTORY_DROP_REJECTED_EVENT, rejectDirectory);
    return () => window.removeEventListener(DESKTOP_DIRECTORY_DROP_REJECTED_EVENT, rejectDirectory);
  }, [t]);

  useEffect(() => {
    const rejectVirtualFile = () => {
      setDragActive(false);
      setFilePick(null);
      setPickerError(t('agentManagement.form.uploadVirtualFileUnsupported'));
    };
    window.addEventListener(DESKTOP_VIRTUAL_FILE_DROP_REJECTED_EVENT, rejectVirtualFile);
    return () => window.removeEventListener(DESKTOP_VIRTUAL_FILE_DROP_REJECTED_EVENT, rejectVirtualFile);
  }, [t]);

  useDialogFocusTrap({ dialogRef, onEscape: onCancel, escapeDisabled: submitting });

  const handleConfirm = async () => {
    if (!filePick || submitting) return;
    setSubmitting(true);
    let stagedPath: string;
    try {
      // 两通道统一先换受控暂存路径：浏览器 File 走 HTTP multipart 上传
      // （upload-temp），桌面本机路径由服务端复制进同一暂存根
      // （assets.stage_local），防护一致。
      stagedPath = browserFile
        ? await uploadAssetPackage(browserFile)
        : await stageLocalAssetPackage(filePick.path);
    } catch (error) {
      // 只就地收敛上传/暂存阶段失败（服务端契约码 → i18n 通用映射）。
      setPickerError(t(assetIssueKey(error)));
      setSubmitting(false);
      return;
    }
    // 暂存成功：清掉此前失败尝试残留的暂存文案，防止直接重试确认的场景下
    // 陈旧 pickerError 盖住父组件经 error 属性回传的细化文案（渲染优先级
    // pickerError > error）。
    setPickerError(null);
    try {
      // 导入阶段交给父组件既有的 import + install + 回滚链：其失败由父组件
      // 自行捕获并按页签细化文案（assetIssueKeyForKind）经 error 属性回传；
      // 此处不 catch，避免通用映射的 pickerError 覆盖细化文案（渲染时
      // pickerError 优先于 error 属性）。
      await onConfirm(stagedPath, kind);
    } finally {
      // 导入终态（成功或失败）后暂存包均不再复用：显式回收避免失败路径
      // 残留到 TTL（#8399）；discard 自身失败静默，由服务端 TTL 兜底。
      // 重试确认会重新上传换取新暂存路径，不影响再次导入。
      void discardAssetPackage(stagedPath);
      setSubmitting(false);
    }
  };

  const typeHint = kind === 'group' ? t('agentManagement.group.form.uploadHint') : t('agentManagement.form.uploadHint');
  const uploadPlaceholder = t(
    desktopReady
      ? 'agentManagement.form.uploadPlaceholder'
      : 'agentManagement.form.webUploadPlaceholder',
  );
  return createPortal(
    <div
      className="agent-management-selection-overlay agent-group-upload-dialog-overlay"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting) onCancel();
      }}
    >
      <section
        ref={dialogRef}
        className="agent-management-upload-dialog agent-group-upload-dialog"
        role="dialog"
        aria-modal="true"
        tabIndex={-1}
        aria-labelledby="agent-group-upload-dialog-title"
        onMouseDown={(event) => event.stopPropagation()}
        data-testid="agent-group-upload-dialog"
      >
        <header>
          <h2 id="agent-group-upload-dialog-title">{t('agentManagement.actions.createByUpload')}</h2>
          <button
            type="button"
            onClick={onCancel}
            aria-label={t('common.close')}
            disabled={submitting}
            data-testid="agent-group-upload-dialog-close"
          >
            <X size={18} aria-hidden="true" />
          </button>
        </header>
        <p className="agent-management-upload-dialog__hint" data-testid="agent-management-group-upload-dialog-hint">
          <Info size={14} aria-hidden="true" />
          <span className="agent-management-upload-dialog__hint-copy">{typeHint}</span>
        </p>
        <div
          className="agent-group-upload-dialog__kind"
          role="tablist"
          aria-label={t('agentManagement.group.form.uploadKindLabel')}
        >
          <span className="agent-group-upload-dialog__label">{t('agentManagement.group.form.uploadKindLabel')}</span>
          <div className="agent-group-upload-dialog__options">
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'agent'}
              className={kind === 'agent' ? 'is-active' : ''}
              data-testid="agent-group-upload-agent-tab"
              onClick={() => handleKindChange('agent')}
            >
              <span className="agent-group-upload-dialog__radio" aria-hidden="true" />
              {t('agentManagement.group.form.uploadAgentTab')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'group'}
              className={kind === 'group' ? 'is-active' : ''}
              data-testid="agent-group-upload-group-tab"
              onClick={() => handleKindChange('group')}
            >
              <span className="agent-group-upload-dialog__radio" aria-hidden="true" />
              {t('agentManagement.group.form.uploadGroupTab')}
            </button>
          </div>
        </div>
        <div
          className={`agent-management-upload-picker${dragActive ? ' is-dragging' : ''}${pickerError ? ' has-error' : ''}`}
          data-testid="agent-group-upload-picker"
          role={filePick ? undefined : 'button'}
          tabIndex={filePick || submitting ? -1 : 0}
          aria-label={filePick ? undefined : uploadPlaceholder}
          onKeyDown={(event) => {
            if ((event.key === 'Enter' || event.key === ' ') && !filePick && !submitting) {
              event.preventDefault();
              void handleBrowse();
            }
          }}
          onClick={() => {
            if (!filePick) void handleBrowse();
          }}
          onDragOver={(event) => {
            if (filePick || !Array.from(event.dataTransfer.types).includes('Files')) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = 'copy';
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={(event) => {
            if (filePick || !Array.from(event.dataTransfer.types).includes('Files')) return;
            event.preventDefault();
            setDragActive(false);
            const file = event.dataTransfer.files[0] as (File & { path?: string }) | undefined;
            if (!file) return;
            if (desktopReady) {
              // 桌面壳：File.path 可用，本机路径经 assets.stage_local 复制入暂存。
              acceptPick(pickFromDroppedFile(file));
              return;
            }
            // 纯浏览器：无 path，收下 File 对象走统一上传通道（仅 .zip）。
            acceptBrowserFile(file);
          }}
        >
          {filePick ? (
            <div className="agent-management-upload-picker__selected">
              <FileArchive size={22} aria-hidden="true" />
              <div>
                <p title={filePick.filename}>{filePick.filename}</p>
                <small>{formatFileSize(filePick.size)}</small>
              </div>
              <button
                type="button"
                aria-label={t('agentManagement.form.removeUpload')}
                data-testid="agent-group-upload-remove-file"
                onClick={(event) => {
                  event.stopPropagation();
                  setFilePick(null);
                  setBrowserFile(null);
                  setPickerError(null);
                }}
                disabled={submitting}
              >
                <X size={16} aria-hidden="true" />
              </button>
            </div>
          ) : browsing ? (
            <Loader2 size={22} aria-hidden="true" className="agent-management-upload-picker__spinner" />
          ) : (
            <>
              <UpFileIcon aria-hidden="true" />
              <span>{uploadPlaceholder}</span>
            </>
          )}
        </div>
        <input
          ref={browserInputRef}
          type="file"
          accept=".zip"
          hidden
          tabIndex={-1}
          aria-hidden="true"
          data-testid="agent-management-group-upload-browser-file-input"
          onChange={handleBrowserFileChange}
        />
        {pickerError || error ? (
          <p className="agent-management-upload-dialog__error" role="alert">
            {pickerError || error}
          </p>
        ) : null}
        <footer>
          <button
            type="button"
            className="agent-management-button agent-management-button--secondary"
            data-testid="agent-group-upload-cancel"
            onClick={onCancel}
            disabled={submitting}
          >
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="agent-management-button agent-management-button--primary"
            data-testid="agent-group-upload-confirm"
            onClick={() => void handleConfirm()}
            disabled={!filePick || submitting}
          >
            {submitting ? t('agentManagement.actions.uploading') : t('common.confirm')}
          </button>
        </footer>
      </section>
    </div>,
    document.body,
  );
}
