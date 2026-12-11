import { settingsNavigationIcons } from '../../../../assets/settings';
import type { SettingsModuleDefinition } from '../../registry/types';
import { PersonalContextSettingsModule } from './PersonalContextSettingsModule';
import { FEATURE_PERSONAL_CONTEXT_UI } from '../../../../featureFlags';

/**
 * 个人上下文设置模块——排在「频道」模块之后。
 * 仿 channels 模块：单 section + 单 custom item，render 指向自绘面板。
 */
export const personalContextSettingsModule: SettingsModuleDefinition = {
  id: 'personalContext',
  titleKey: 'settingsPanel.categories.personalContext',
  icon: settingsNavigationIcons.personalContext,
  source: FEATURE_PERSONAL_CONTEXT_UI ? 'personalContext' : undefined,
  sections: [
    {
      id: 'personalContext',
      separatedRows: true,
      items: [{ id: 'personalContext-panel', component: 'custom', render: PersonalContextSettingsModule }],
    },
    ...(FEATURE_PERSONAL_CONTEXT_UI ? [{
      id: 'personalContext-vision',
      items: [
        { id: 'pcs-vision-model', component: 'select' as const, key: 'vision_model_ref', options: [],
          optionsFromSource: true, allowReselect: true, interactiveWhileSaving: true },
      ],
    }] : []),
  ],
};
