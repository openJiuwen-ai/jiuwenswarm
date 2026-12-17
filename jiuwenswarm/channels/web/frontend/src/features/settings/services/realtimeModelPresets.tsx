import presets from '../../../../../../../resources/realtime_models.json';
import qwenLogo from '../../../assets/providers/qwen.svg';
import doubaoLogo from '../../../assets/providers/doubao.svg';
import { Server } from 'lucide-react';
import type { MultimodalConnection } from './multimodalSettings';

export type RealtimeProvider = keyof typeof presets;
const icons = { qwen_omni: qwenLogo, doubao: doubaoLogo };
export function realtimeProvider(provider: unknown): RealtimeProvider {
  return provider === 'vllm_omni_ws' ? provider : provider === 'doubao' ? provider : 'qwen_omni';
}
export function realtimeProviderLabel(provider: unknown): string {
  return presets[realtimeProvider(provider)].label;
}
export function realtimeProviderIcon(provider: unknown) {
  const selected = realtimeProvider(provider);
  if (selected === 'vllm_omni_ws') return <Server aria-hidden data-testid="settings-video-duplex-model-icon" />;
  return <img src={icons[selected]} alt="" aria-hidden data-testid="settings-video-duplex-model-icon" />;
}
export const realtimeProviderOptions = Object.entries(presets)
  .filter(([provider]) => provider !== 'vllm_omni_ws')
  .map(([provider, preset]) => ({
    value: provider,
    label: <><span className="settings-select__icon">{realtimeProviderIcon(provider)}</span>{preset.label}</>,
  }));
export function realtimeConnection(initial: Partial<MultimodalConnection> = {}): MultimodalConnection {
  const provider = realtimeProvider(initial.provider);
  const preset = presets[provider];
  const text = (key: keyof MultimodalConnection, fallback: string) =>
    typeof initial[key] === 'string' ? initial[key] as string : fallback;
  return { provider, protocol: 'realtime', api_base: text('api_base', preset.api_base),
    model_name: text('model_name', preset.model_name), voice: text('voice', preset.voice), api_key: text('api_key', '') };
}

/** Doubao 1.2.6.1 accepts realtime audio but does not support image understanding. */
export function realtimeSupportsImageInput(connection: Partial<MultimodalConnection>): boolean {
  return !(realtimeProvider(connection.provider) === 'doubao' && connection.model_name?.trim() === '1.2.6.1');
}
