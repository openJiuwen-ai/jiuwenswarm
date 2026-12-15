import type { ComponentType, ElementType } from 'react';

export type I18nKey = string;
export type SettingsModuleId =
  'general' | 'models' | 'agent' | 'browser' | 'channels' | 'personalContext' | 'archivedTasks' | 'security' | 'experimental' | (string & {});
export type SettingsAccessLevel = 'hidden' | 'readOnly' | 'editable';
export type SettingsCompositionMode = 'base' | 'extended';
export type SettingsSource = 'config' | 'browser' | 'locale' | 'multimodal' | 'personalContext';
export type SettingValue = string | number | boolean;
export type SettingsAccessNode =
  | { kind: 'module'; moduleId: string }
  | { kind: 'section'; moduleId: string; sectionId: string }
  | { kind: 'item'; moduleId: string; sectionId: string; itemId: string };
export type SettingsSectionAccessNode = Extract<SettingsAccessNode, { kind: 'section' }>;
export type SettingsAccessContext = { compositionMode: SettingsCompositionMode };
export type SettingsAccessResult = { level: SettingsAccessLevel; reasonKey?: I18nKey };
export interface SettingsAccessPolicy {
  evaluate: (node: SettingsAccessNode, context: SettingsAccessContext) => SettingsAccessResult;
}
export type SettingsCapabilitySnapshot = {
  revision: string;
  capabilities: Readonly<Record<string, SettingsAccessLevel>>;
};
export type SettingsAccessBinding = {
  target: SettingsAccessNode;
  capability: string;
  reasonKey?: I18nKey;
};
type SettingItemBase = {
  id: string;
  rowClassName?: string;
  replaceable?: boolean;
  /** Override the module source when a settings group contains multiple persistence services. */
  source?: SettingsSource;
};
export type SettingSelectOption = {
  value: SettingValue;
} & ({ labelKey: I18nKey; label?: never } | { label: string; labelKey?: never });
export type SettingSelectConfigurationProps = {
  value: SettingValue;
  onSave: (updates: Record<string, SettingValue>) => Promise<void>;
  onClose: () => void;
};
export type SettingSubItems = {
  show: 'always' | 'when-parent-checked';
  disabled: 'never' | 'when-parent-unchecked';
  /** Turning the parent switch off also turns off every sub-item switch in the same save. */
  uncheckWithParent?: boolean;
  items: readonly SettingItemDefinition[];
};
export type SettingsCustomItemProps = {
  disabled: boolean;
  /** Report an active editor so a parent switch cannot unmount its unsaved draft. */
  onEditingChange?: (editing: boolean) => void;
};
export type SettingItemDefinition =
  | (SettingItemBase & {
      component: 'switch';
      key: string;
      /** A false read-only capability disables the switch. */
      availableWhen?: string;
      /** Read-only reason code for the unavailable tooltip. */
      unavailableReasonKey?: string;
      errorDisplay?: 'inline' | 'toast';
      /** Set false when backend validation must succeed before changing the visible value. */
      optimistic?: boolean;
      subItems?: SettingSubItems;
      configure?: ComponentType<{ onSave: () => Promise<void>; onClose: () => void }>;
    })
  | (SettingItemBase & {
      component: 'select';
      key: string;
      options: readonly SettingSelectOption[] | ((values: Readonly<Record<string, unknown>>) => readonly SettingSelectOption[]);
      optionsFromSource?: boolean;
      placeholderKey?: I18nKey;
      controlSuffix?: ComponentType;
      /** Revalidate even when the user selects the current value. */
      allowReselect?: boolean;
      /** A newer choice may replace an in-flight asynchronous validation. */
      interactiveWhileSaving?: boolean;
      configure?: ComponentType<{ onClose: () => void }>;
      buildUpdates?: (value: SettingValue, values: Readonly<Record<string, unknown>>) => Record<string, SettingValue>;
      configureSelection?: ComponentType<SettingSelectConfigurationProps>;
    })
  | (SettingItemBase & {
      component: 'input';
      key: string;
      errorDisplay?: 'inline';
      inputType?: 'text' | 'password';
      inputMode?: 'text' | 'numeric';
      required?: boolean;
    })
  | (SettingItemBase & {
      component: 'custom';
      render: ComponentType<SettingsCustomItemProps>;
    });
export interface SettingsSectionDefinition {
  id: string;
  titleKey?: I18nKey;
  descriptionKey?: I18nKey;
  separatedRows?: boolean;
  /** Keep related editors and asynchronous actions from changing each other's configuration. */
  exclusiveEditing?: boolean;
  items: readonly SettingItemDefinition[];
}
export interface SettingsModuleDefinition {
  id: SettingsModuleId;
  titleKey: I18nKey;
  descriptionKey?: I18nKey;
  /** The module renders its own page title and introductory content. */
  hideHeader?: boolean;
  icon: ElementType;
  source?: SettingsSource;
  sections: readonly SettingsSectionDefinition[];
}
export interface SettingsPageDefinition {
  id: string;
  compositionMode: SettingsCompositionMode;
  modules: readonly SettingsModuleDefinition[];
  accessPolicy: SettingsAccessPolicy;
  requiredI18nKeys?: readonly I18nKey[];
}
export type SettingsModuleContribution = {
  module: SettingsModuleDefinition;
  afterModuleId?: SettingsModuleId;
  access: Omit<SettingsAccessBinding, 'target'>;
};
export type SettingsItemReplacement = {
  target: Extract<SettingsAccessNode, { kind: 'item' }>;
  item: SettingItemDefinition;
};
export interface SettingsPageOverlay {
  id: string;
  addModules?: readonly SettingsModuleContribution[];
  replaceItems?: readonly SettingsItemReplacement[];
  accessBindings?: readonly SettingsAccessBinding[];
  requiredI18nKeys?: readonly I18nKey[];
}
