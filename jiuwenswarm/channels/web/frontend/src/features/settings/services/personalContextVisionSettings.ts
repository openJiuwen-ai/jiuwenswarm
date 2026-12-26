import type { SettingValue } from '../registry/types';
import type { SettingsRequest } from './settingsContract';
import type { ModelEntry } from '../../../types';
import { getModelDisplayName } from '../modules/models/modelPresentation';

export function personalContextVisionModelOptions(models: readonly ModelEntry[]) {
  return models.filter((model) => model.is_free !== true).map((model) => ({
    value: model.model_id || model.model_name, label: getModelDisplayName(model),
  }));
}

export type PersonalContextVisionState = {
  values: Record<string, unknown>;
  pending: Record<string, SettingValue>;
  loading: boolean;
  feedback: { key: string; state: 'checking' | 'saved' | 'error'; message?: string; code?: string; unconfirmed?: boolean } | null;
};

/** Keep the effective selection until validation and persistence both succeed. */
export class PersonalContextVisionSettings {
  private revision = 0;
  private readRevision = 0;
  private recoveryRevision = 0;
  private recoveryTimer: ReturnType<typeof setTimeout> | undefined;
  private cancelRead: (() => void) | undefined;
  private inactive = false;
  private listeners = new Set<() => void>();
  private state: PersonalContextVisionState = {
    values: { vision_model_ref: '' }, pending: {}, loading: false, feedback: null,
  };

  constructor(private request: SettingsRequest) {}

  getSnapshot = () => this.state;
  subscribe = (listener: () => void) => {
    this.inactive = false;
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
      if (this.listeners.size === 0) {
        this.inactive = true;
        ++this.readRevision;
        this.cancelRead?.();
        this.cancelRecovery();
      }
    };
  };

  private update(patch: Partial<PersonalContextVisionState>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  async load() {
    if (this.inactive) return;
    const revision = this.revision;
    const readRevision = ++this.readRevision;
    this.update({ loading: true });
    try {
      const values = await this.boundedRequest('personal_context.runtime.get_config', undefined, 15000, true);
      if (values && revision === this.revision && readRevision === this.readRevision) this.update({ values: { ...values, vision_model_ref: values.vision_model_ref ?? '' } });
    } catch (error) {
      if (revision === this.revision && readRevision === this.readRevision) this.update({ feedback: {
        key: 'vision_model_ref', state: 'error', message: error instanceof Error ? error.message : undefined,
        code: String((error as { code?: unknown })?.code ?? ''), unconfirmed: this.state.feedback?.unconfirmed,
      } });
    } finally {
      if (revision === this.revision && readRevision === this.readRevision) this.update({ loading: false });
    }
  }

  private async boundedRequest(method: string, params: Record<string, unknown> | undefined, timeoutMs: number, read = false) {
    if (read) this.cancelRead?.();
    let timeout: ReturnType<typeof setTimeout> | undefined;
    let abandon = () => {};
    const boundedWait = new Promise<null>((resolve, reject) => {
      abandon = () => resolve(null);
      timeout = setTimeout(() => reject(Object.assign(new Error(), { code: 'REQUEST_TIMEOUT' })), timeoutMs);
    });
    if (read) this.cancelRead = abandon;
    try {
      // Transport timeouts start after connection readiness. Bound our complete
      // wait without cancelling a Host transaction or the shared connection.
      return await Promise.race([
        this.request<Record<string, unknown>>(method, params, { timeoutMs }),
        boundedWait,
      ]);
    } finally {
      clearTimeout(timeout);
      if (read && this.cancelRead === abandon) this.cancelRead = undefined;
    }
  }

  private async reconcile() {
    if (this.inactive) return;
    const revision = this.revision;
    const readRevision = ++this.readRevision;
    try {
      const values = await this.boundedRequest('personal_context.runtime.get_config', undefined, 2000, true);
      if (values && revision === this.revision && readRevision === this.readRevision) this.update({ values: {
        ...values, vision_model_ref: values.vision_model_ref ?? '',
      } });
    } catch { /* Preserve confirmed values and the latest validation feedback if readback fails. */ }
    finally {
      if (revision === this.revision && readRevision === this.readRevision) this.update({ loading: false });
    }
  }

  private cancelRecovery() {
    ++this.recoveryRevision;
    clearTimeout(this.recoveryTimer);
    this.recoveryTimer = undefined;
  }

  private recoverUncertainSave() {
    this.cancelRecovery();
    const revision = this.revision;
    const recoveryRevision = this.recoveryRevision;
    const schedule = (remaining: number) => {
      if (!remaining || this.inactive || revision !== this.revision || recoveryRevision !== this.recoveryRevision) return;
      this.recoveryTimer = setTimeout(async () => {
        this.recoveryTimer = undefined;
        await this.reconcile();
        schedule(remaining - 1);
      }, 1000);
    };
    // Limited best-effort refresh. A late Host transaction has no fixed total
    // deadline, so these reads never turn an uncertain save into a confirmed one.
    schedule(3);
  }

  async save(updates: Record<string, SettingValue>) {
    const keys = Object.keys(updates);
    const key = keys[0];
    if (key !== 'vision_model_ref' || keys.length !== 1) {
      throw new Error('Unknown personal context vision setting');
    }
    const revision = ++this.revision;
    ++this.readRevision;
    this.cancelRead?.();
    this.cancelRecovery();
    this.update({ pending: updates, loading: false, feedback: { key, state: 'checking', unconfirmed: this.state.feedback?.unconfirmed } });
    try {
      const values = await this.boundedRequest('personal_context.runtime.patch_config', { patch: updates }, 70000);
      if (!values) return;
      if (revision === this.revision) {
        ++this.readRevision;
        this.cancelRead?.();
        this.update({
          values: { ...values, vision_model_ref: values.vision_model_ref ?? '' }, pending: {}, feedback: { key, state: 'saved' },
        });
      } else {
        // An earlier accepted transaction may finish after a newer validation failed.
        await this.reconcile();
      }
    } catch (error) {
      const uncertain = ['REQUEST_TIMEOUT', 'WS_CLOSED', 'WS_DISCONNECTED'].includes(String((error as { code?: unknown })?.code));
      if (revision === this.revision) this.update({
        pending: {}, feedback: { key, state: 'error', message: error instanceof Error ? error.message : undefined,
          code: String((error as { code?: unknown })?.code ?? ''),
          unconfirmed: uncertain || this.state.feedback?.unconfirmed },
      });
      else if (uncertain && this.state.feedback && this.state.feedback.state !== 'saved') {
        this.update({ feedback: { ...this.state.feedback, unconfirmed: true } });
      }
      await this.reconcile();
      if (uncertain && revision === this.revision) this.recoverUncertainSave();
      throw error;
    }
  }
}
