/**
 * 附件草稿按会话隔离存储。
 *
 * 空会话首屏连接就绪 / history 返回期间 `hasConversation` 会翻转，
 * ChatPanel 随之卸载并重建 InputArea；附件草稿若只存在组件本地 state，
 * 上传完成回调写回已卸载实例会静默丢卡片，去重表也随之清空，重复选择
 * 同一文件会再次上传产生 `-1` 副本；切换会话时本地 state 同样会串用。
 *
 * 草稿提升到此 store 后按 sessionId 隔离：上传回调 / 去重表始终读写
 * 发起上传的会话，组件重挂或切换会话后仍能取回对应草稿。
 */

export type AttachmentDraftKind = 'image' | 'document';
export type AttachmentDraftStatus = 'uploading' | 'ready' | 'error';

export interface AttachmentDraft {
  id: string;
  kind: AttachmentDraftKind;
  filename: string;
  mimeType: string;
  size: number;
  /** File.lastModified；重复选择同一文件时用于去重（name + size + lastModified）。 */
  lastModified?: number;
  status: AttachmentDraftStatus;
  base64Data?: string;
  previewUrl?: string;
  persistedMediaItem?: Record<string, unknown>;
  error?: string;
  file?: File;
  /** Absolute local path from desktop native picker (WebView2 has no File.path). */
  localPath?: string;
  /** Enterprise MinIO object URL after upload-obs (no local absolute path). */
  obsUrl?: string;
}

export type AttachmentDraftUpdater =
  | AttachmentDraft[]
  | ((previous: AttachmentDraft[]) => AttachmentDraft[]);

export interface AttachmentDraftStore {
  subscribe: (listener: () => void) => () => void;
  getAttachments: (sessionId: string) => AttachmentDraft[];
  setAttachments: (sessionId: string, updater: AttachmentDraftUpdater) => AttachmentDraft[];
}

const EMPTY_ATTACHMENTS: AttachmentDraft[] = [];

export function createAttachmentDraftStore(): AttachmentDraftStore {
  const draftsBySession = new Map<string, AttachmentDraft[]>();
  const listeners = new Set<() => void>();

  const emit = () => {
    listeners.forEach((listener) => listener());
  };

  return {
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    getAttachments(sessionId) {
      return draftsBySession.get(sessionId) ?? EMPTY_ATTACHMENTS;
    },
    setAttachments(sessionId, updater) {
      const previous = draftsBySession.get(sessionId) ?? EMPTY_ATTACHMENTS;
      const next = typeof updater === 'function' ? updater(previous) : updater;
      if (next === previous) return previous;
      if (next.length === 0) {
        draftsBySession.delete(sessionId);
      } else {
        draftsBySession.set(sessionId, next);
      }
      emit();
      return next;
    },
  };
}

export const attachmentDraftStore = createAttachmentDraftStore();
