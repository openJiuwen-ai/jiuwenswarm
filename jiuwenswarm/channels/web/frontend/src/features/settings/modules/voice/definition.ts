import { AudioWaveform } from 'lucide-react';
import type { SettingsModuleDefinition } from '../../registry/types';
import { TaskAsrSetting, TaskFullDuplexSetting } from '../experimental/ExperimentalSettings';

export const voiceModule: SettingsModuleDefinition = {
  id: 'voice',
  titleKey: 'settingsPanel.categories.voice',
  descriptionKey: 'settingsPanel.voice.description',
  icon: AudioWaveform,
  source: 'config',
  sections: [
    {
      id: 'voice',
      items: [
        { id: 'task-full-duplex-enabled', component: 'custom', render: TaskFullDuplexSetting },
      ],
    },
    {
      id: 'asr',
      titleKey: 'settingsPanel.experimental.taskAsr',
      items: [{ id: 'task-asr-enabled', component: 'custom', render: TaskAsrSetting }],
    },
    {
      id: 'playback',
      titleKey: 'settingsPanel.voice.playback',
      items: [
        { id: 'automatic-tts-enabled', component: 'switch', key: 'automatic_tts_enabled', source: 'voicePlayback' },
      ],
    },
  ],
};
