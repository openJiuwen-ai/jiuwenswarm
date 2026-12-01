export type Provider = 'qwen_omni';
export type ReplyLanguage = 'match' | 'zh-CN' | 'en';

export type SettingsValues = {
  video_live_provider: Provider;
  qwen_omni_realtime_url: string;
  qwen_omni_api_key: string;
  qwen_omni_model: string;
  qwen_omni_voice: string;
  reply_language: ReplyLanguage;
};

export function isConfigured(values: SettingsValues, secretLengths: Record<string, number>): boolean {
  const hasSecret = (key: 'qwen_omni_api_key') =>
    Boolean(values[key].trim() || secretLengths[key] > 0);
  if (values.video_live_provider === 'qwen_omni') {
    return Boolean(
      values.qwen_omni_realtime_url.trim() && values.qwen_omni_model.trim() && hasSecret('qwen_omni_api_key'),
    );
  }
  return false;
}
