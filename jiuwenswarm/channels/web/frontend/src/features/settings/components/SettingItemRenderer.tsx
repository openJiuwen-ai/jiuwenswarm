import { useCallback, useContext, useEffect, useId, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, FieldError, Input, Select, Switch, toast, type SelectOption } from '../../../components/ui';
import { useAdaptiveTooltip } from '../../../hooks/useAdaptiveTooltip';
import type { SettingItemDefinition, SettingValue } from '../registry/types';
import { parseConfigBoolean } from '../services/settingsContract';
import { useSettingsServices } from '../services/SettingsServicesProvider';
import { formatSettingsSaveError, InlineSaveFeedbackContext } from '../services/settingsSaveFeedback';
import { SettingsSourceProvider, useSettingsSource, type SettingsSourceOption } from '../services/SettingsSourceProvider';
import { useUnsavedChanges } from '../services/useUnsavedChanges';
import { SettingRow } from './SettingRow';

type EditingChange = (id: string, editing: boolean) => void;

function settingFieldKey(key: string, suffix: 'title' | 'description' | 'placeholder' | 'unavailableDescription'): string {
  return `settingsPanel.fields.${key}.${suffix}`;
}

function UnavailableSwitch({ reason, children }: { reason: string; children: ReactNode }) {
  const { tooltip, handlers } = useAdaptiveTooltip();
  return (
    <>
      <span
        className="setting-row__unavailable-switch"
        data-testid="settings-unavailable-switch"
        data-tooltip={reason}
        aria-label={reason}
        tabIndex={0}
        {...handlers}
      >
        {children}
      </span>
      {tooltip}
    </>
  );
}

function InlineSettingInput({
  item,
  disabled,
  onEditingChange,
}: {
  item: Extract<SettingItemDefinition, { component: 'input' }>;
  disabled: boolean;
  onEditingChange?: EditingChange;
}) {
  const { t } = useTranslation();
  const source = useSettingsSource();
  const value = String(source.values[item.key] ?? '');
  const saving = source.savingKeys.has(item.key);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [error, setError] = useState('');
  const hasChanges = editing && draft.trim() !== value;
  useUnsavedChanges(`settings-input:${item.id}`, hasChanges);

  useEffect(() => {
    if (!editing) setDraft(value);
  }, [editing, value]);
  useEffect(() => {
    onEditingChange?.(item.id, editing);
    return () => onEditingChange?.(item.id, false);
  }, [editing, item.id, onEditingChange]);

  const cancel = () => {
    setDraft(value);
    setError('');
    setEditing(false);
  };
  const save = async () => {
    setError('');
    await source.save({ [item.key]: draft.trim() }, item.id);
    setEditing(false);
  };

  return (
    <div className={`settings-inline-input${error ? ' settings-inline-input--error' : ''}`} data-testid="settings-inline-input" data-variant={item.id}>
      <Input
        type={item.inputType ?? 'text'}
        inputMode={item.inputMode}
        invalid={Boolean(error)}
        aria-describedby={error ? `settings-input-error-${item.id}` : undefined}
        aria-label={t(settingFieldKey(item.key, 'title'))}
        value={editing ? draft : value}
        placeholder={t(settingFieldKey(item.key, 'placeholder'))}
        readOnly={!editing}
        disabled={disabled || saving}
        onChange={(next) => { setDraft(next); setError(''); }}
        data-testid="settings-inline-input-field"
        data-variant={item.id}
      />
      {editing ? (
        <div className="settings-inline-input__actions">
          <Button size="sm" disabled={saving} onClick={cancel} data-testid="settings-inline-input-cancel-btn" data-variant={item.id}>
            {t('common.cancel')}
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={disabled || saving || !hasChanges || (item.required === true && !draft.trim())}
            onClick={() => void save().catch((cause) => {
              if (item.errorDisplay === 'inline') setError(cause instanceof Error ? cause.message : t('common.error'));
            })}
            data-testid="settings-inline-input-save-btn"
            data-variant={item.id}
          >
            {t('common.save')}
          </Button>
        </div>
      ) : (
        <Button size="sm" disabled={disabled || saving} onClick={() => setEditing(true)} data-testid="settings-inline-input-modify-btn" data-variant={item.id}>
          {t('common.modify')}
        </Button>
      )}
      {error && (
        <div id={`settings-input-error-${item.id}`} className="settings-inline-input__error" role="alert">
          <FieldError testId="settings-inline-input-error">{error}</FieldError>
        </div>
      )}
    </div>
  );
}

function SimpleSettingItem({
  item,
  disabled,
  onEditingChange,
  error,
}: {
  item: Exclude<SettingItemDefinition, { component: 'custom' }>;
  disabled: boolean;
  onEditingChange?: EditingChange;
  error?: { id: string; message: string };
}) {
  const { t } = useTranslation();
  const { isConnected } = useSettingsServices();
  const source = useSettingsSource();
  const [editingSubItems, setEditingSubItems] = useState<ReadonlySet<string>>(() => new Set());
  const [configuring, setConfiguring] = useState(false);
  const [pendingSelection, setPendingSelection] = useState<SettingValue | null>(null);
  const reportSubItemEditing = useCallback<EditingChange>((id, editing) => {
    setEditingSubItems((current) => {
      if (editing === current.has(id)) return current;
      const next = new Set(current);
      if (editing) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  useEffect(() => {
    if (item.component !== 'switch' && item.component !== 'select') return undefined;
    const editing = item.component === 'switch' ? editingSubItems.size > 0 : pendingSelection !== null;
    onEditingChange?.(item.id, editing);
    return () => onEditingChange?.(item.id, false);
  }, [editingSubItems.size, item.component, item.id, onEditingChange, pendingSelection]);

  const saving = source.savingKeys.has(item.key);
  const controlDisabled = disabled || !isConnected || (saving && !(item.component === 'select' && item.interactiveWhileSaving));
  const title = t(settingFieldKey(item.key, 'title'));
  const description = t(settingFieldKey(item.key, 'description'));
  const feedback = source.feedbackFor?.(item.key);
  let control;

  if (item.component === 'switch') {
    const Configuration = item.configure;
    const unavailable = item.availableWhen !== undefined && !parseConfigBoolean(source.values[item.availableWhen]);
    const checked = parseConfigBoolean(source.values[item.key]);
    const unavailableDescription = settingFieldKey(item.key, 'unavailableDescription');
    const switchDescription = unavailable ? t(unavailableDescription) : description;
    const buildSwitchUpdates = (next: boolean): Record<string, boolean> => {
      const updates: Record<string, boolean> = { [item.key]: next };
      if (!next && item.subItems?.uncheckWithParent) {
        item.subItems.items.forEach((subItem) => {
          if (subItem.component === 'switch') updates[subItem.key] = false;
        });
      }
      return updates;
    };
    control = (
      <Switch
        aria-label={title}
        aria-describedby={error?.id}
        checked={checked}
        disabled={controlDisabled || configuring || editingSubItems.size > 0 || unavailable}
        onChange={(next) => {
          if (next && Configuration && (source.requiresConfiguration?.(item.key) ?? true)) setConfiguring(true);
          else void source.save(
            buildSwitchUpdates(next), item.id,
            item.optimistic === undefined ? undefined : { optimistic: item.optimistic },
          ).catch(() => undefined);
        }}
        data-testid="settings-switch"
        data-variant={item.id}
      />
    );
    if (unavailable) {
      const reason = item.unavailableReasonKey ? source.values[item.unavailableReasonKey] : undefined;
      const tooltipText = typeof reason === 'string' && reason
        ? t(`settingsPanel.fields.${item.key}.unavailableReasons.${reason}`, { defaultValue: switchDescription })
        : switchDescription;
      control = <UnavailableSwitch reason={tooltipText}>{control}</UnavailableSwitch>;
    }
    const enabled = checked && !unavailable;
    const showSubItems = item.subItems?.show === 'always' || enabled;
    const subItemsDisabled = disabled || (item.subItems?.disabled === 'when-parent-unchecked' && !enabled);
    return (
      <>
        <SettingRow
          className={item.rowClassName}
          title={title}
          description={<>{switchDescription}{error && <span className="setting-row__error" id={error.id} role="alert" data-testid="settings-item-error" data-variant={item.id}>{error.message}</span>}</>}
          subSettings={
            item.subItems && showSubItems
              ? item.subItems.items.map((subItem) => (
                  <SettingItemRenderer
                    key={subItem.id}
                    item={subItem}
                    disabled={subItemsDisabled}
                    onEditingChange={reportSubItemEditing}
                  />
                ))
              : undefined
          }
        >
          {control}
        </SettingRow>
        {configuring && Configuration ? (
          <Configuration
            onSave={async () => {
              await source.save(buildSwitchUpdates(true), item.id, { optimistic: false });
            }}
            onClose={() => setConfiguring(false)}
          />
        ) : null}
      </>
    );
  }

  if (item.component === 'select') {
    if (item.optionsFromSource && !source.optionsFor) throw new Error(`Settings source has no options for ${item.key}`);
    const entries: readonly SettingsSourceOption[] = item.optionsFromSource ? source.optionsFor!(item.key)
      : (typeof item.options === 'function' ? item.options(source.values) : item.options)
        .map((option) => ({ ...option, label: option.labelKey ? t(option.labelKey) : option.label ?? '' }));
    const selectedIndex = entries.findIndex((option) => Object.is(option.value, source.values[item.key]));
    const options: SelectOption[] = entries.map((option, index) => ({
      value: String(index),
      title: option.title ?? option.label,
      label: (
        <span className="settings-select__label" data-testid="settings-select-label">
          {option.icon ? <span className="settings-select__icon">{option.icon}</span> : null}
          {option.label}
        </span>
      ),
    }));
    if (item.configure) options.push({ value: 'configure', label: t('settingsPanel.models.addModel') });
    control = (
      <Select
        className="settings-select"
        placeholder={source.loading ? t('common.loading') : item.placeholderKey ? t(item.placeholderKey) : undefined}
        aria-label={title}
        title={entries[selectedIndex]?.label}
        allowReselect={item.allowReselect}
        value={String(selectedIndex)}
        disabled={controlDisabled || pendingSelection !== null || (entries.length === 0 && !item.configure)}
        options={options}
        onChange={(index) => {
          if (index === 'configure') {
            setConfiguring(true);
            return;
          }
          const option = entries[Number(index)];
          if (!option || (!item.allowReselect && Object.is(option.value, source.values[item.key]))) return;
          if (item.configureSelection) setPendingSelection(option.value);
          else {
            const updates = item.buildUpdates?.(option.value, source.values) ?? { [item.key]: option.value };
            void source.save(updates, item.id).catch(() => undefined);
          }
        }}
        data-testid="settings-select"
        data-variant={item.id}
      />
    );
  } else {
    control = <InlineSettingInput item={item} disabled={disabled || !isConnected} onEditingChange={onEditingChange} />;
  }

  const Configuration = item.component === 'select' ? item.configureSelection : undefined;
  return (
    <>
      <SettingRow
        title={title}
        description={feedback ? (
          <>
            {description}
            <span
              className={feedback.error ? 'setting-row__error' : undefined}
              role={feedback.error ? 'alert' : 'status'}
              data-testid="settings-source-feedback"
            >
              <br />
              {feedback.message}
            </span>
          </>
        ) : description}
        className={item.component === 'select' ? 'setting-row--select' : undefined}
      >
        {control}
        {item.component === 'select' && item.controlSuffix ? <item.controlSuffix /> : null}
      </SettingRow>
      {item.component === 'select' && configuring && item.configure ? (
        <item.configure onClose={() => setConfiguring(false)} />
      ) : null}
      {Configuration && pendingSelection !== null ? (
        <Configuration
          value={pendingSelection}
          onSave={async (updates) => {
            await source.save(updates, item.id, { optimistic: false });
            setPendingSelection(null);
          }}
          onClose={() => setPendingSelection(null)}
        />
      ) : null}
    </>
  );
}

function FeedbackSettingItem({
  item,
  disabled,
  onEditingChange,
}: {
  item: Extract<SettingItemDefinition, { component: 'switch' }>;
  disabled: boolean;
  onEditingChange?: EditingChange;
}) {
  const { t } = useTranslation();
  const { saveQueue } = useSettingsServices();
  const registerInlineFeedback = useContext(InlineSaveFeedbackContext);
  const errorId = useId();
  const subscribe = useCallback((listener: () => void) => saveQueue.subscribe(listener), [saveQueue]);
  const saveStatus = useSyncExternalStore(subscribe, saveQueue.getSnapshot, saveQueue.getSnapshot);
  useEffect(() => registerInlineFeedback(item.id), [item.id, registerInlineFeedback]);
  const message = saveStatus.status === 'error' && saveStatus.operation === item.id
    ? formatSettingsSaveError(saveStatus.error, t)
    : undefined;
  useEffect(() => {
    if (item.errorDisplay !== 'toast' || !message) return undefined;
    const key = toast.open({
      id: `settings-save-error:${item.id}`, content: message, variant: 'error',
      testId: 'settings-item-error-toast', dataVariant: item.id,
    });
    return () => toast.close(key);
  }, [item.errorDisplay, item.id, message]);
  const error = item.errorDisplay === 'inline' && message ? { id: errorId, message } : undefined;
  return <SimpleSettingItem item={item} disabled={disabled} onEditingChange={onEditingChange} error={error} />;
}

export function SettingItemRenderer({
  item,
  disabled = false,
  onEditingChange,
}: {
  item: SettingItemDefinition;
  disabled?: boolean;
  onEditingChange?: EditingChange;
}) {
  const reportCustomEditing = useCallback(
    (editing: boolean) => {
      onEditingChange?.(item.id, editing);
    },
    [item.id, onEditingChange],
  );
  if (item.source) {
    return (
      <SettingsSourceProvider source={item.source}>
        <SettingItemRenderer
          item={{ ...item, source: undefined }}
          disabled={disabled}
          onEditingChange={onEditingChange}
        />
      </SettingsSourceProvider>
    );
  }
  if (item.component === 'custom') {
    const CustomItem = item.render;
    return <CustomItem disabled={disabled} onEditingChange={reportCustomEditing} />;
  }
  if (item.component === 'switch' && item.errorDisplay !== undefined) {
    return <FeedbackSettingItem item={item} disabled={disabled} onEditingChange={onEditingChange} />;
  }
  return <SimpleSettingItem item={item} disabled={disabled} onEditingChange={onEditingChange} />;
}
