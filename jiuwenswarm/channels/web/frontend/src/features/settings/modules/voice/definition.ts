// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { AudioWaveform } from 'lucide-react';
import type { SettingsModuleDefinition } from '../../registry/types';
import { TaskAsrSetting, TaskFullDuplexSetting } from '../experimental/ExperimentalSettings';
import { VoiceCatalogSetting } from './VoiceCatalogSetting';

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
        { id: 'voice-catalog', component: 'custom', render: VoiceCatalogSetting },
      ],
    },
    {
      id: 'tts',
      titleKey: 'settingsPanel.voice.speechSynthesis',
      items: [
        { id: 'tts-api-base', component: 'input', key: 'tts_api_base' },
        {
          id: 'tts-api-key',
          component: 'input',
          key: 'tts_api_key',
          inputType: 'password',
        },
        { id: 'tts-model', component: 'input', key: 'tts_model' },
        { id: 'tts-voice', component: 'input', key: 'tts_voice' },
      ],
    },
    {
      id: 'asr',
      titleKey: 'settingsPanel.experimental.taskAsr',
      items: [{ id: 'task-asr-enabled', component: 'custom', render: TaskAsrSetting }],
    },
  ],
};
