export type Provider = 'qwen_omni' | 'doubao' | 'vllm_omni_ws';
export type ReplyLanguage = 'match' | 'zh-CN' | 'en';

export type SettingsValues = {
  video_live_provider: Provider;
  vllm_omni_realtime_url: string;
  vllm_omni_model: string;
  vllm_omni_api_key: string;
  qwen_omni_realtime_url: string;
  qwen_omni_api_key: string;
  qwen_omni_model: string;
  qwen_omni_voice: string;
  doubao_realtime_url: string;
  doubao_model: string;
  doubao_voice: string;
  doubao_api_key: string;
  reply_language: ReplyLanguage;
};

export const EMPTY_SETTINGS: SettingsValues = {
  video_live_provider: 'qwen_omni',
  vllm_omni_realtime_url: '',
  vllm_omni_model: '',
  vllm_omni_api_key: '',
  qwen_omni_realtime_url: '',
  qwen_omni_api_key: '',
  qwen_omni_model: '',
  qwen_omni_voice: '',
  doubao_realtime_url: '',
  doubao_model: '',
  doubao_voice: '',
  doubao_api_key: '',
  reply_language: 'match',
};

export const REALTIME_SECRET_KEYS = ['qwen_omni_api_key', 'doubao_api_key', 'vllm_omni_api_key'] as const;

export interface SettingsPayload {
  enabled: boolean;
  values: SettingsValues;
  defaults: Partial<SettingsValues>;
  configured_secret_lengths: Record<string, number>;
  restart_required?: boolean;
}

export function secretPlaceholder(length?: number): string {
  return Number.isSafeInteger(length) && Number(length) > 0 ? '*'.repeat(Number(length)) : '';
}

export function isConfigured(values: SettingsValues, secretLengths: Record<string, number>): boolean {
  const hasSecret = (key: 'qwen_omni_api_key' | 'doubao_api_key') =>
    Boolean(values[key].trim() || secretLengths[key] > 0);
  if (values.video_live_provider === 'vllm_omni_ws') {
    try {
      const url = new URL(values.vllm_omni_realtime_url);
      return ['ws:', 'wss:'].includes(url.protocol) && !url.username && !url.password && !!values.vllm_omni_model.trim();
    } catch { return false; }
  }
  if (values.video_live_provider === 'doubao') return hasSecret('doubao_api_key');
  if (values.video_live_provider === 'qwen_omni') {
    return hasSecret('qwen_omni_api_key');
  }
  return false;
}
