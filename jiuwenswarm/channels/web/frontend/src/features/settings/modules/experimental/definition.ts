// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { settingsNavigationIcons } from '../../../../assets/settings';
import type { SettingsModuleDefinition } from '../../registry/types';
import {
  A2UISetting,
  ExternalCliCustomAgentsItem,
  REASetting,
  RSISetting,
  TrajectoryDiagnosisSetting,
} from './ExperimentalSettings';
import { A4PSettings } from './A4PSettings';
import { MusicGenSettings } from '../agent/AgentSettings';
import { TtsProviderConfiguration, TtsSynthesisCheck, ttsModelOptions, ttsModelUpdates, ttsProviderOptions, ttsVoiceOptions } from './TtsSettings';

export const experimentalModule: SettingsModuleDefinition = {
  id: 'experimental',
  titleKey: 'settingsPanel.categories.experimental',
  icon: settingsNavigationIcons.experimental,
  source: 'config',
  sections: [
    {
      id: 'tts',
      titleKey: 'settingsPanel.experimental.tts',
      exclusiveEditing: true,
      items: [
        { id: 'tts-provider', component: 'select', key: 'tts_provider', options: ttsProviderOptions, configureSelection: TtsProviderConfiguration },
        { id: 'tts-api-base', component: 'input', key: 'tts_api_base', required: true },
        { id: 'tts-api-key', component: 'input', key: 'tts_api_key', inputType: 'password', required: true },
        { id: 'tts-model', component: 'select', key: 'tts_model', options: ttsModelOptions, buildUpdates: ttsModelUpdates },
        { id: 'tts-voice', component: 'select', key: 'tts_voice', options: ttsVoiceOptions },
        { id: 'tts-test', component: 'custom', render: TtsSynthesisCheck },
      ],
    },
    {
      id: 'acp-session-sidebar',
      items: [{
        id: 'acp-session-sidebar-enabled',
        component: 'switch',
        key: 'acp_session_sidebar_enabled',
        optimistic: false,
      }],
    },
    {
      id: 'external-cli-custom-agents',
      titleKey: 'settingsPanel.experimental.externalCliAgents',
      items: [{ id: 'external-cli-custom-agents', component: 'custom', render: ExternalCliCustomAgentsItem }],
    },
    {
      id: 'microphone-streaming',
      titleKey: 'voiceStreaming.settingsTitle',
      items: [
        { id: 'meeting-vad-start-threshold', component: 'input', key: 'meeting_vad_start_threshold' },
        { id: 'meeting-vad-start-frames', component: 'input', key: 'meeting_vad_start_frames' },
      ],
    },
    {
      id: 'rsi',
      titleKey: 'settingsPanel.experimental.rsi',
      items: [{ id: 'rsi-enabled', component: 'custom', render: RSISetting }],
    },
    {
      id: 'rea',
      titleKey: 'settingsPanel.experimental.rea',
      items: [{ id: 'rea-enabled', component: 'custom', render: REASetting }],
    },
    {
      id: 'a2ui',
      titleKey: 'settingsPanel.experimental.a2ui',
      items: [{ id: 'a2ui', component: 'custom', render: A2UISetting }],
    },
    {
      id: 'a4p',
      titleKey: 'a4pSettings.title',
      separatedRows: true,
      items: [{ id: 'a4p-settings', component: 'custom', render: A4PSettings }],
    },
    {
      id: 'trajectory-ui',
      titleKey: 'settingsPanel.experimental.trajectoryUi',
      items: [
        { id: 'trajectory-diagnosis-enabled', component: 'custom', render: TrajectoryDiagnosisSetting },
      ],
    },
    {
      id: 'skill-pack',
      titleKey: 'settingsPanel.experimental.skillPack',
      items: [
        {
          id: 'discover-skill-pack-enabled',
          component: 'switch',
          key: 'symphony_evolution_enabled',
        },
      ],
    },
    {
      id: 'kv-cache-affinity',
      titleKey: 'settingsPanel.experimental.kvCacheAffinity',
      items: [
        {
          id: 'kv-cache-affinity-enabled',
          component: 'switch',
          key: 'kv_cache_affinity_enabled',
          optimistic: false,
          errorDisplay: 'toast',
        },
      ],
    },
    {
      id: 'team-message-delivery',
      titleKey: 'settingsPanel.experimental.teamMessageDelivery',
      items: [{ id: 'team-message-delivery-enabled', component: 'switch', key: 'team_message_delivery_enabled' }],
    },
    {
      id: 'team-organization',
      titleKey: 'settingsPanel.experimental.teamOrganization',
      items: [{ id: 'team-organization-ui-enabled', component: 'switch', key: 'team_organization_ui_enabled' }],
    },
    {
      id: 'team-scheduled-dispatch',
      titleKey: 'settingsPanel.experimental.teamCluster',
      items: [
        {
          id: 'team-scheduled-dispatch-enabled',
          component: 'switch',
          key: 'team_scheduled_dispatch_enabled',
          subItems: {
            show: 'always',
            disabled: 'when-parent-unchecked',
            uncheckWithParent: true,
            items: [
              { id: 'team-leader-goal-enabled', component: 'switch', key: 'team_leader_goal_enabled' },
              { id: 'team-task-verification-enabled', component: 'switch', key: 'team_task_verification_enabled' },
              { id: 'team-member-messaging-enabled', component: 'switch', key: 'team_member_messaging_enabled' },
              { id: 'team-member-subtasks-enabled', component: 'switch', key: 'team_member_subtasks_enabled' },
              { id: 'team-code-todo-reminder-disabled', component: 'switch', key: 'team_code_todo_reminder_disabled' },
            ],
          },
        },
        {
          // 会话控制：决定输入框“+”菜单里各会话级团队选项是否出现。子开关不随父开关
          // 一起关闭，重新打开会话控制时保留上次的选择。
          id: 'team-session-control-enabled',
          component: 'switch',
          key: 'team_session_control_enabled',
          subItems: {
            show: 'when-parent-checked',
            disabled: 'when-parent-unchecked',
            items: [
              { id: 'team-session-git-identity-enabled', component: 'switch', key: 'team_session_git_identity_enabled' },
              {
                id: 'team-session-leader-harness-enabled',
                component: 'switch',
                key: 'team_session_leader_harness_enabled',
              },
              { id: 'team-session-hitt-enabled', component: 'switch', key: 'team_session_hitt_enabled' },
            ],
          },
        },
      ],
    },
    {
      id: 'tool-optimize',
      titleKey: 'settingsPanel.experimental.toolOptimize',
      items: [
        {
          id: 'progressive-tool-optimize-enabled',
          component: 'switch',
          key: 'progressive_tool_optimize',
        },
      ],
    },
    {
      id: 'computer-control',
      titleKey: 'settingsPanel.experimental.computerControl',
      items: [
        {
          id: 'cua-agent-enabled',
          component: 'switch',
          key: 'cua_agent_enabled',
          availableWhen: 'cua_backend_available',
          unavailableReasonKey: 'cua_backend_unavailable_reason',
        },
      ],
    },
    {
      id: 'design-mode',
      titleKey: 'settingsPanel.experimental.designMode',
      items: [
        {
          id: 'comfyui-workflow-enabled',
          component: 'switch',
          key: 'comfyui_workflow_enabled',
        },
        { id: 'music-gen-settings', component: 'custom', render: MusicGenSettings },
      ],
    },
  ],
};
