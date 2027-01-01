import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ModelEntry, VendorFetchModelsResult, VendorPreset, VendorPresetMap } from '../../../../types';
import { Button } from '../../../../components/ui';
import { Form, FormDialog, useForm, useFormState, type FormItem } from '../../../../components/form';
import { buildModelValidationPayload } from '../../services/settingsContract';
import { SettingsConfirmDialog } from '../../components';
import { useSettingsFormDialogClose } from '../../services/useSettingsFormDialogClose';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { OpenAIAccountSettings, useOpenAIAccountController } from './OpenAIAccountField';
import { ModelNameField } from './ModelNameField';
import { ModelProviderSelect } from './ModelProviderSelect';
import { getPresetApiBasePlaceholder } from './modelVendorLabels';
import {
  CUSTOM_VENDOR_SELECTION,
  OPENAI_ACCOUNT_SELECTION,
  applyModelProtocol,
  applyVendorSelection,
  createModelDraft,
  customReasoningProfile,
  findVendorPreset,
  modelDraftToEntry,
  normalizeModelOptions,
  rebaseModelDraft,
  reconcileModelReasoning,
  reconcileModelOutputTokens,
  syncDisplayNameWithModelName,
  type ModelDraft,
  type ModelProtocol,
} from './modelAdapters';
import { modelErrorDetail, validateModelDraft } from './modelValidation';
import { useCustomModelDiscovery } from './useCustomModelDiscovery';
import {
  CUSTOM_REASONING_LEVELS,
  buildReasoningOptions,
  customReasoningTemplates,
  fixedReasoningValue,
  reasoningDefaults,
  resolveModelReasoning,
} from './modelReasoning';
import { ModelReasoningPreview } from './ModelReasoningPreview';
import { ContextWindowField } from './ContextWindowField';
import { OutputTokenField } from './OutputTokenField';
import { getAnthropicOutputTokenCap } from './outputTokens';

type ConnectionFailure = {
  error: string;
  snapshot: ModelEntry;
};

const FETCH_REASON_KEYS: Record<string, string> = {
  'no remote models endpoint': 'noEndpoint',
  'api_key required for fetch': 'apiKeyRequired',
  'remote fetch failed or empty': 'remoteFailed',
  'remote returned HTTP 401': 'remoteAuthFailed',
  'remote returned HTTP 403': 'remoteAuthFailed',
  'remote returned HTTP 429': 'remoteRateLimited',
};

function getPresetStatusKey(
  preset: VendorPreset | undefined,
  apiKey: string,
  options: readonly string[],
): string | undefined {
  if (!preset) return undefined;
  if (preset.models_needs_key && !apiKey.trim()) return 'settingsPanel.models.noPresetModelsApiKeyRequired';
  if (!preset.models_endpoint)
    return options.length > 0
      ? 'settingsPanel.models.fetchReasons.noEndpoint'
      : 'settingsPanel.models.noPresetModelsNoEndpoint';
  return options.length > 0 ? undefined : 'settingsPanel.models.noPresetModels';
}

function getModelFetchKey(preset: VendorPreset, apiKey: string): string {
  return JSON.stringify([preset.plan, preset.vendor_key, apiKey.trim()]);
}

export function ModelDialog({
  model,
  models,
  modelsLoading,
  modelsError,
  catalog,
  catalogLoading,
  catalogError,
  saving,
  onClose,
  onSave,
  onRetryModels,
  onRetryCatalog,
}: {
  model?: ModelEntry;
  models: ModelEntry[];
  modelsLoading: boolean;
  modelsError: string;
  catalog: VendorPresetMap;
  catalogLoading: boolean;
  catalogError: string;
  saving: boolean;
  onClose: () => void;
  onSave: (model: ModelEntry) => Promise<void>;
  onRetryModels: () => void;
  onRetryCatalog: () => void;
}) {
  const { t } = useTranslation();
  const { isConnected, request } = useSettingsServices();
  const initialValues = useMemo(() => createModelDraft(model, catalog), [catalog, model]);
  const form = useForm({ initialValues });
  useFormState(form);
  const [submitting, setSubmitting] = useState(false);
  const [testing, setTesting] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [modelOptions, setModelOptions] = useState<string[]>(() =>
    normalizeModelOptions(findVendorPreset(catalog, initialValues.vendor_selection)?.model_options ?? []),
  );
  const [fetchStatus, setFetchStatus] = useState(() => {
    const preset = findVendorPreset(catalog, initialValues.vendor_selection);
    const options = normalizeModelOptions(preset?.model_options ?? []);
    const statusKey = getPresetStatusKey(preset, initialValues.api_key, options);
    return statusKey ? t(statusKey) : '';
  });
  const [validationFailure, setValidationFailure] = useState<ConnectionFailure | null>(null);
  const [saveError, setSaveError] = useState('');
  const [logoutConfirmation, setLogoutConfirmation] = useState(false);
  const catalogBaseline = useRef(initialValues);
  const connectionChanged = useRef(false);
  /** Last model_name that auto-filled (or seeded) the display name; used so typing does not sync until blur/select. */
  const aliasSyncedFromModelName = useRef(initialValues.model_name);
  const validationRequestId = useRef(0);
  const fetchRequestId = useRef(0);
  const fetchedModelLists = useRef(new Set<string>());
  const closeBlocked = submitting || saving;
  const { discardConfirmationOpen, requestClose, cancelDiscard, confirmDiscard } = useSettingsFormDialogClose({
    id: 'model-dialog',
    form,
    closeBlocked,
    onClose,
  });
  const values = form.getValues();
  const hasUnchangedApiKey = model?.has_api_key === true && !connectionChanged.current;
  const editingSelf = model
    ? { model_id: model.model_id, origin_index: model.origin_index }
    : undefined;
  const errors = validateModelDraft(values, models, editingSelf, catalog, t, hasUnchangedApiKey);
  const account = values.vendor_selection === OPENAI_ACCOUNT_SELECTION;
  const preset = findVendorPreset(catalog, values.vendor_selection);
  const custom = values.vendor_selection === CUSTOM_VENDOR_SELECTION;
  // A cleared key field still saves with the stored key while the connection is unchanged,
  // so the model list is asked for with that key as well.
  const customDiscovery = useCustomModelDiscovery({
    active: custom,
    apiBase: values.api_base,
    apiKey: hasUnchangedApiKey && !values.api_key.trim() ? initialValues.api_key : values.api_key,
    protocol: values.protocol,
    modelId: editingSelf?.model_id,
    request,
  });
  const reasoning = values.vendor_selection && !custom
    ? resolveModelReasoning(catalog, preset, values.model_name, values.protocol)
    : null;
  const customProfile = customReasoningProfile(values);
  const outputTokenCap = values.protocol === 'anthropic'
    ? getAnthropicOutputTokenCap(values.model_name)
    : undefined;
  const applyModelDraft = useCallback(
    (draft: ModelDraft): void => {
      form.setValues(reconcileModelReasoning(reconcileModelOutputTokens(draft), catalog));
      form.clearValidate(['reasoning_level', 'custom_reasoning_level', 'reasoning_template', 'reasoning_value']);
    },
    [catalog, form],
  );
  const openAIAccount = useOpenAIAccountController({
    active: account,
    model: modelDraftToEntry(values, model, catalog, connectionChanged.current),
    connected: isConnected,
    request,
    onModelPatch: (patch) => {
      const current = form.getValues();
      let next = {
        ...current,
        ...(patch.model_name !== undefined ? { model_name: patch.model_name } : {}),
        ...(patch.api_base !== undefined ? { api_base: patch.api_base } : {}),
        ...(patch.api_key !== undefined ? { api_key: patch.api_key } : {}),
      };
      if (next.model_name !== current.model_name) {
        invalidateConnectionState();
        next = syncDisplayNameWithModelName(next, aliasSyncedFromModelName.current);
        if (!current.alias.trim() || current.alias.trim() === aliasSyncedFromModelName.current.trim()) {
          aliasSyncedFromModelName.current = next.model_name.trim();
        }
      }
      applyModelDraft(next);
      if (next.alias !== current.alias) form.validate('alias');
    },
  });

  const saveDisabled =
    !isConnected || modelsLoading || Boolean(modelsError) || submitting || saving || testing || fetching ||
    catalogLoading || Boolean(catalogError) || !catalog.reasoning || (account && openAIAccount.busy);

  const describePresetStatus = (targetPreset: VendorPreset | undefined, apiKey: string, options: readonly string[]) => {
    const statusKey = getPresetStatusKey(targetPreset, apiKey, options);
    return statusKey ? t(statusKey) : '';
  };

  const updateModelOptions = (options: readonly string[]) => {
    const normalizedOptions = normalizeModelOptions(options);
    setModelOptions(normalizedOptions);
    return normalizedOptions;
  };

  useEffect(
    () => () => {
      validationRequestId.current += 1;
      fetchRequestId.current += 1;
    },
    [],
  );

  useEffect(() => {
    if (!catalog.reasoning) return;
    const current = form.getValues();
    const next = createModelDraft(model, catalog);
    if (
      !model?.vendor_key ||
      connectionChanged.current ||
      !next.vendor_selection ||
      next.vendor_selection === CUSTOM_VENDOR_SELECTION ||
      current.vendor_selection === next.vendor_selection
    ) {
      applyModelDraft(current);
      return;
    }
    const rebasedValues = rebaseModelDraft(current, catalogBaseline.current, next);
    form.reset(next);
    applyModelDraft(rebasedValues);
    aliasSyncedFromModelName.current = rebasedValues.model_name;
    catalogBaseline.current = next;
    const nextPreset = findVendorPreset(catalog, next.vendor_selection);
    const nextOptions = normalizeModelOptions(nextPreset?.model_options ?? []);
    setModelOptions(nextOptions);
    setFetchStatus(describePresetStatus(nextPreset, next.api_key, nextOptions));
  }, [applyModelDraft, catalog, form, model, t]);

  const invalidateConnectionState = () => {
    validationRequestId.current += 1;
    fetchRequestId.current += 1;
    setTesting(false);
    setFetching(false);
    setValidationFailure(null);
    setFetchStatus('');
  };

  const updateCustomReasoning = (level: string, template: string) => {
    form.setValues(reasoningDefaults(level, values.protocol, template));
    form.clearValidate(['custom_reasoning_level', 'reasoning_template', 'reasoning_value']);
    invalidateConnectionState();
  };

  const updateProtocol = (protocol: ModelProtocol) => {
    connectionChanged.current = true;
    invalidateConnectionState();
    const next = applyModelProtocol(form.getValues(), protocol, catalog);
    applyModelDraft(next);
    setFetchStatus(describePresetStatus(findVendorPreset(catalog, next.vendor_selection), next.api_key, modelOptions));
  };

  const updateVendor = (selection: string) => {
    connectionChanged.current = true;
    invalidateConnectionState();
    fetchedModelLists.current.clear();
    const current = form.getValues();
    let next = applyVendorSelection(current, selection, catalog);
    const previousModelName = current.model_name.trim();
    const previousSync = aliasSyncedFromModelName.current.trim();
    // Keep an auto-generated display name aligned with the preset default model;
    // manual display names remain unchanged across provider switches.
    if (!next.model_name.trim()) {
      const alias = current.alias.trim();
      if (!alias || alias === previousModelName || alias === previousSync) {
        next = { ...next, alias: '' };
      }
      aliasSyncedFromModelName.current = '';
    } else {
      const alias = current.alias.trim();
      if (!alias || alias === previousModelName || alias === previousSync) {
        next = { ...next, alias: next.model_name };
      }
      aliasSyncedFromModelName.current = next.model_name.trim();
    }
    const nextPreset = findVendorPreset(catalog, selection);
    const nextOptions = normalizeModelOptions(nextPreset?.model_options ?? []);
    applyModelDraft(next);
    form.clearValidate(['api_key', 'model_name', 'alias']);
    setModelOptions(nextOptions);
    setFetchStatus(describePresetStatus(nextPreset, next.api_key, nextOptions));
  };

  const buildEntry = () => modelDraftToEntry(form.getValues(), model, catalog, connectionChanged.current);

  const persist = async (snapshot: ModelEntry) => {
    setSubmitting(true);
    setSaveError('');
    try {
      await onSave(snapshot);
      onClose();
    } catch (error) {
      setSaveError(modelErrorDetail(error, t) || t('settingsPanel.feedback.saveFailed'));
    } finally {
      setSubmitting(false);
    }
  };

  const validateAndSave = async () => {
    if (saveDisabled) return;
    if (Object.keys(errors).length) {
      form.validate();
      return;
    }
    const currentRequestId = ++validationRequestId.current;
    const snapshot = buildEntry();
    if (hasUnchangedApiKey && !snapshot.api_key.trim()) {
      await persist(snapshot);
      return;
    }
    setTesting(true);
    setSaveError('');
    setValidationFailure(null);
    try {
      const payload = buildModelValidationPayload(snapshot);
      // New custom drafts must not inherit credentials or options from a same-name model.
      if (custom && !snapshot.model_id) payload.reasoning_profile ??= null;
      await request('config.validate_model', payload, { timeoutMs: 60_000 });
      if (currentRequestId === validationRequestId.current) {
        setTesting(false);
        await persist(snapshot);
      }
    } catch (error) {
      if (currentRequestId === validationRequestId.current) {
        const detail = modelErrorDetail(error, t);
        setValidationFailure({
          error: detail
            ? t('settingsPanel.models.validationFailedWithDetail', { detail })
            : t('settingsPanel.models.validationFailed'),
          snapshot,
        });
      }
    } finally {
      if (currentRequestId === validationRequestId.current) setTesting(false);
    }
  };

  const fetchModels = async () => {
    const currentValues = form.getValues();
    const currentPreset = findVendorPreset(catalog, currentValues.vendor_selection);
    if (!currentPreset || fetching) return;
    if (!currentPreset.models_endpoint || (currentPreset.models_needs_key && !currentValues.api_key.trim())) {
      const nextOptions = updateModelOptions(currentPreset.model_options);
      setFetchStatus(describePresetStatus(currentPreset, currentValues.api_key, nextOptions));
      return;
    }
    const currentRequestId = ++fetchRequestId.current;
    setFetching(true);
    setFetchStatus(t('settingsPanel.models.fetchModelsLoading'));
    try {
      const result = await request<VendorFetchModelsResult>(
        'vendors.fetch_models',
        {
          vendor_key: currentPreset.vendor_key,
          plan: currentPreset.plan,
          api_key: currentValues.api_key.trim(),
        },
        { timeoutMs: 30_000 },
      );
      if (currentRequestId !== fetchRequestId.current) return;
      if (!Array.isArray(result.models) || !result.models.every((name) => typeof name === 'string')) {
        throw new Error(t('settingsPanel.models.fetchModelsInvalidResponse'));
      }
      const nextOptions = normalizeModelOptions(result.models);
      if (result.source === 'remote') {
        if (nextOptions.length === 0) throw new Error(t('settingsPanel.models.fetchModelsInvalidResponse'));
        updateModelOptions(nextOptions);
        fetchedModelLists.current.add(getModelFetchKey(currentPreset, currentValues.api_key));
        setFetchStatus(t('settingsPanel.models.fetchModelsRemote', { count: nextOptions.length }));
      } else if (result.source === 'preset' && result.reason) {
        updateModelOptions([]);
        const reasonKey = FETCH_REASON_KEYS[result.reason];
        setFetchStatus(reasonKey ? t(`settingsPanel.models.fetchReasons.${reasonKey}`) : result.reason);
      } else {
        throw new Error(t('settingsPanel.models.fetchModelsUnrecognizedResult'));
      }
    } catch (error) {
      if (currentRequestId === fetchRequestId.current) {
        updateModelOptions([]);
        const message = error instanceof Error ? error.message : t('settingsPanel.models.fetchModelsFailed');
        setFetchStatus(message);
      }
    } finally {
      if (currentRequestId === fetchRequestId.current) setFetching(false);
    }
  };

  const openModelList = () => {
    const currentValues = form.getValues();
    const currentPreset = findVendorPreset(catalog, currentValues.vendor_selection);
    if (!currentPreset) return;
    if (!currentPreset.models_endpoint || (currentPreset.models_needs_key && !currentValues.api_key.trim())) {
      const nextOptions = updateModelOptions(currentPreset.model_options);
      setFetchStatus(describePresetStatus(currentPreset, currentValues.api_key, nextOptions));
      return;
    }
    const fetchKey = getModelFetchKey(currentPreset, currentValues.api_key);
    if (fetchedModelLists.current.has(fetchKey)) return;
    void fetchModels();
  };

  const anthropicUnavailable = Boolean(preset && (!preset.supports_anthropic || !preset.anthropic_base));
  const protocolOptions = [
    { value: 'openai', label: t('settingsPanel.models.protocols.openai') },
    {
      value: 'anthropic',
      label: t('settingsPanel.models.protocols.anthropic'),
      disabled: anthropicUnavailable,
      disabledReason: anthropicUnavailable ? t('settingsPanel.models.protocols.anthropicUnavailable') : undefined,
    },
  ];

  const formItems: FormItem<ModelDraft>[] = [];
  formItems.push({
    name: 'vendor_selection',
    label: t('settingsPanel.models.vendor'),
    component: 'custom',
    required: true,
    render: ({ id, value, error, disabled, onBlur }) => (
      <div className="settings-model-provider-field">
        <ModelProviderSelect
          id={id}
          value={String(value ?? '')}
          protocol={values.protocol}
          catalog={catalog}
          disabled={disabled}
          invalid={Boolean(error)}
          onChange={updateVendor}
          onBlur={onBlur}
        />
        {account ? (
          <OpenAIAccountSettings
            controller={openAIAccount}
            connected={isConnected}
            disabled={testing || submitting || saving}
            onRequestLogout={() => setLogoutConfirmation(true)}
          />
        ) : null}
      </div>
    ),
  });
  if (!account) {
    formItems.push({
      name: 'protocol',
      label: t('settingsPanel.models.protocol'),
      component: 'select',
      required: !hasUnchangedApiKey,
      options: protocolOptions,
      onChange: (value) => updateProtocol(value as ModelProtocol),
    });
    if (custom || !preset?.api_base) {
      formItems.push({
        name: 'api_base',
        label: t('settingsPanel.fields.api_base.title'),
        component: 'input',
        required: true,
        placeholder: preset
          ? getPresetApiBasePlaceholder(preset.vendor_key, t)
          : t('settingsPanel.fields.api_base.placeholder'),
        onChange: () => {
          form.setValues({ kv_cache_affinity: false });
          connectionChanged.current = true;
          invalidateConnectionState();
        },
        onBlur: customDiscovery.onConnectionFieldBlur,
      });
    }
    if (custom && values.protocol === 'openai') {
      formItems.push({
        name: 'kv_cache_affinity',
        label: t('settingsPanel.models.affinityCapability'),
        component: 'switch',
        switchLabel: t('settingsPanel.models.affinityCapability'),
        description: t('settingsPanel.models.affinityCapabilityDescription'),
      });
    }
    formItems.push({
      name: 'api_key',
      label: t('settingsPanel.models.apiKeyLabel'),
      component: 'input',
      type: 'password',
      required: true,
      passwordVisibilityLabels: {
        show: t('settingsPanel.common.showValue'),
        hide: t('settingsPanel.common.hideValue'),
      },
      placeholder: t('settingsPanel.fields.api_key.placeholder'),
      onChange: (_apiKey, nextValues) => {
        invalidateConnectionState();
        fetchedModelLists.current.clear();
        const nextPreset = findVendorPreset(catalog, nextValues.vendor_selection);
        if (!nextPreset) return;
        const nextOptions = updateModelOptions([]);
        setFetchStatus(describePresetStatus(nextPreset, nextValues.api_key, nextOptions));
      },
      onBlur: customDiscovery.onConnectionFieldBlur,
    });
  }
  formItems.push({
    name: 'model_name',
    label: t('settingsPanel.models.model'),
    component: 'custom',
    required: true,
    helpTips: t('settingsPanel.models.modelIdHint'),
    onChange: (_, next) => {
      if (next.model_name === values.model_name) return;
      invalidateConnectionState();
      applyModelDraft({ ...next, kv_cache_affinity: false });
    },
    onBlur: (_modelName, nextValues) => {
      const previous = aliasSyncedFromModelName.current;
      const synced = syncDisplayNameWithModelName(nextValues, previous);
      applyModelDraft(synced);
      if (!nextValues.alias.trim() || nextValues.alias.trim() === previous.trim()) {
        aliasSyncedFromModelName.current = synced.model_name.trim();
      }
      form.validate('alias');
    },
    render: ({ id, value, error, disabled, onChange, onBlur }) => (
      <ModelNameField
        id={id}
        value={String(value ?? '')}
        mode={values.model_input_mode}
        allowCustomValue={Boolean(preset)}
        options={account ? openAIAccount.modelOptions : custom ? customDiscovery.options : modelOptions}
        disabled={disabled || (account ? !openAIAccount.authenticated : !model && !values.vendor_selection)}
        invalid={Boolean(error)}
        fetchStatus={account ? openAIAccount.modelStatus : custom ? customDiscovery.status : fetchStatus}
        fetchStatusTone={account ? openAIAccount.modelStatusTone : custom ? customDiscovery.statusTone : 'neutral'}
        fetching={account ? openAIAccount.loadingModels : custom ? customDiscovery.fetching : fetching}
        showRefresh={account || Boolean(preset) || customDiscovery.supported}
        fetchDisabled={
          account
            ? !isConnected ||
              !openAIAccount.authenticated ||
              testing ||
              openAIAccount.loadingModels ||
              submitting ||
              saving
            : custom
              ? !isConnected || customDiscovery.fetching || testing || submitting || saving
              : !isConnected ||
                !preset?.models_endpoint ||
                (Boolean(preset?.models_needs_key) && !values.api_key.trim()) ||
                testing ||
                fetching ||
                submitting ||
                saving
        }
        emptyText={
          account
            ? t(
                openAIAccount.authenticated
                  ? 'config.openaiAccount.noModelsAvailable'
                  : 'config.openaiAccount.needLoginForModel',
              )
            : custom
              ? t('settingsPanel.models.customModelsUnavailable')
              : preset
                ? t(getPresetStatusKey(preset, values.api_key, modelOptions) ?? 'settingsPanel.models.noModelResults')
                : t('settingsPanel.models.noModelResults')
        }
        onOpen={account ? () => undefined : custom ? customDiscovery.ensureLoaded : openModelList}
        onFetch={() => void (account ? openAIAccount.refreshModels() : custom ? customDiscovery.refresh() : fetchModels())}
        onChange={onChange}
        onBlur={onBlur}
      />
    ),
  });
  formItems.push({
    name: 'alias',
    label: t('settingsPanel.models.customName'),
    component: 'input',
    required: true,
    placeholder: t('settingsPanel.models.customNamePlaceholder'),
  });
  formItems.push({
    name: 'context_window_tokens',
    label: t('settingsPanel.models.contextWindow'),
    component: 'custom',
    required: true,
    helpTips: t('settingsPanel.models.contextWindowHint'),
    onChange: invalidateConnectionState,
    render: ({ id, value, error, disabled, onChange, onBlur }) => (
      <ContextWindowField
        id={id}
        value={value}
        error={error}
        disabled={disabled}
        placeholder={t('settingsPanel.models.contextWindowPlaceholder')}
        presetLabel={t('settingsPanel.models.contextWindowPresets')}
        onChange={onChange}
        onBlur={onBlur}
      />
    ),
  });
  formItems.push({
    name: 'max_tokens',
    label: t('settingsPanel.models.outputTokens'),
    component: 'custom',
    required: values.protocol === 'anthropic',
    helpTips: t('settingsPanel.models.outputTokensHint'),
    onChange: invalidateConnectionState,
    render: ({ id, value, error, disabled, onChange, onBlur }) => (
      <OutputTokenField
        id={id}
        value={value}
        error={error}
        disabled={disabled}
        placeholder={t('settingsPanel.models.outputTokensPlaceholder')}
        presetLabel={t('settingsPanel.models.outputTokensPresets')}
        unlimitedLabel={t('settingsPanel.models.outputTokensUnlimited')}
        showUnlimited={values.protocol === 'openai'}
        maxTokens={outputTokenCap}
        onChange={(nextValue) => {
          form.setFieldValue('max_tokens_is_default', false);
          onChange(nextValue);
        }}
        onBlur={onBlur}
      />
    ),
  });
  if (custom) {
    formItems.push({
      name: 'custom_reasoning_level',
      label: t('settingsPanel.fields.reasoning_level.title'),
      component: 'select',
      options: buildReasoningOptions(
        { options: CUSTOM_REASONING_LEVELS, recommended: null },
        t('settingsPanel.models.reasoning.auto'),
        (level) => t(`settingsPanel.models.reasoning.options.${level}`),
      ),
      onChange: (_, next) => updateCustomReasoning(next.custom_reasoning_level, next.reasoning_template),
    });
    if (customProfile) {
      formItems.push(
        {
          name: 'reasoning_template',
          label: t('settingsPanel.models.reasoning.template'),
          component: 'select',
          helpTips: t('settingsPanel.models.reasoning.templateHint'),
          options: customReasoningTemplates(values.protocol, customProfile.level, customProfile.template).map(
            (template) => ({ value: template, label: t(`settingsPanel.models.reasoning.templates.${template}`) }),
          ),
          onChange: (_, next) => updateCustomReasoning(next.custom_reasoning_level, next.reasoning_template),
        },
        {
          name: 'reasoning_value',
          label: t('settingsPanel.models.reasoning.apiValue'),
          component: 'input',
          disabled: fixedReasoningValue(customProfile.level, customProfile.template) !== undefined,
          onChange: invalidateConnectionState,
        },
      );
    }
  } else if (reasoning && reasoning.options.length > 0) {
    formItems.push({
      name: 'reasoning_level',
      label: t('settingsPanel.fields.reasoning_level.title'),
      component: 'select',
      options: buildReasoningOptions(reasoning, t('settingsPanel.models.reasoning.auto'), (value) =>
        t(`settingsPanel.models.reasoning.options.${value}`, { defaultValue: value }),
      ),
      onChange: invalidateConnectionState,
    });
  }

  return (
    <>
      <FormDialog
        open
        title={t(model ? 'settingsPanel.models.editModel' : 'settingsPanel.models.addModel')}
        submitting={closeBlocked}
        confirmLoading={testing}
        confirmDisabled={saveDisabled}
        confirmLabel={t(
          testing
            ? 'settingsPanel.models.testingConnection'
            : submitting || saving
              ? 'settingsPanel.models.savingModel'
              : 'common.confirm',
        )}
        cancelLabel={t('common.cancel')}
        dialogClassName="settings-model-dialog"
        testIdPrefix="settings-model-dialog"
        onConfirm={() => void validateAndSave()}
        onCancel={requestClose}
      >
        {modelsError ? (
          <div
            className="settings-model-dialog__catalog-status settings-model-dialog__catalog-status--error"
            role="alert"
            data-testid="settings-model-dialog-models-error"
          >
            <span>
              {t('settingsPanel.models.modelsLoadFailedDraftAvailable')}
              <small>{modelsError}</small>
            </span>
            <Button
              size="sm"
              disabled={!isConnected || modelsLoading || testing || submitting || saving}
              onClick={onRetryModels}
              data-testid="settings-model-dialog-models-retry-btn"
            >
              {t('settingsPanel.feedback.retry')}
            </Button>
          </div>
        ) : null}
        {catalogError ? (
          <div
            className="settings-model-dialog__catalog-status settings-model-dialog__catalog-status--error"
            role="alert"
            data-testid="settings-model-dialog-catalog-error"
          >
            <span>
              {t('settingsPanel.models.catalogLoadFailed')}
              <small>{catalogError}</small>
            </span>
            <Button
              size="sm"
              disabled={!isConnected || catalogLoading || testing || submitting || saving}
              onClick={onRetryCatalog}
              data-testid="settings-model-dialog-catalog-retry-btn"
            >
              {t('settingsPanel.feedback.retry')}
            </Button>
          </div>
        ) : null}
        <Form<ModelDraft>
          form={form}
          className={customProfile ? 'settings-model-dialog__reasoning-form' : undefined}
          disabled={testing || submitting || saving}
          optionalText={t('common.optional')}
          showOptional={false}
          testIdPrefix="settings-model-dialog"
          rules={{
            alias: [
              {
                trigger: 'blur',
                validator: (_alias, currentValues) =>
                  validateModelDraft({ ...currentValues }, models, editingSelf, catalog, t).alias,
              },
            ],
            protocol: [{ validator: () => errors.protocol }],
            vendor_selection: [{ validator: () => errors.vendor_selection }],
            model_name: [{ validator: () => errors.model_name }],
            api_key: [{ validator: () => errors.api_key }],
            api_base: [{ validator: () => errors.api_base }],
            reasoning_level: [{ validator: () => errors.reasoning_level }],
            custom_reasoning_level: [{ validator: () => errors.custom_reasoning_level }],
            reasoning_template: [{ validator: () => errors.reasoning_template }],
            reasoning_value: [{ validator: () => errors.reasoning_value }],
            context_window_tokens: [{ validator: () => errors.context_window_tokens }],
            max_tokens: [{ validator: () => errors.max_tokens }],
          }}
          items={formItems}
        />
        {customProfile ? (
          <ModelReasoningPreview
            profile={customProfile}
            modelProvider={values.protocol === 'anthropic' ? 'Anthropic' : 'OpenAI'}
            error={errors.custom_reasoning_level || errors.reasoning_template || errors.reasoning_value}
          />
        ) : null}
        {saveError ? (
          <div className="settings-page__error" role="alert" data-testid="settings-model-dialog-error">
            {saveError}
          </div>
        ) : null}
      </FormDialog>
      <SettingsConfirmDialog
        open={discardConfirmationOpen}
        title={t('settingsPanel.dialog.discardTitle')}
        message={t('settingsPanel.dialog.discardConfirm')}
        onConfirm={confirmDiscard}
        onCancel={cancelDiscard}
      />
      <SettingsConfirmDialog
        open={validationFailure !== null}
        title={t('settingsPanel.models.validationBeforeSaveTitle')}
        message={t('settingsPanel.models.validationBeforeSaveMessage')}
        error={validationFailure?.error}
        confirming={submitting || saving}
        confirmLabel={t('settingsPanel.models.continueSave')}
        cancelLabel={t('settingsPanel.models.returnToEdit')}
        confirmVariant="warning"
        onCancel={() => setValidationFailure(null)}
        onConfirm={() => {
          if (!validationFailure) return;
          const { snapshot } = validationFailure;
          setValidationFailure(null);
          void persist(snapshot);
        }}
      />
      <SettingsConfirmDialog
        open={logoutConfirmation}
        title={t('config.openaiAccount.logoutConfirmTitle')}
        message={t('config.openaiAccount.logoutConfirmMessage')}
        confirming={openAIAccount.loggingOut}
        confirmLabel={t('config.openaiAccount.logoutConfirm')}
        cancelLabel={t('common.cancel')}
        confirmVariant="danger"
        onCancel={() => {
          if (!openAIAccount.loggingOut) setLogoutConfirmation(false);
        }}
        onConfirm={() => {
          void openAIAccount.logout().then(() => setLogoutConfirmation(false));
        }}
      />
    </>
  );
}
