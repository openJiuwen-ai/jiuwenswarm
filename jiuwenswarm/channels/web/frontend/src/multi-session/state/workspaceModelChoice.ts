import type { ModelMenuSource } from '../../services/nativeConnections';
import { getWorkspaceContext, workspaceStorageKey } from '../../services/nativeWorkspaceStorage';
import type { ModelEntry, ModelSelection } from '../../types';

// Store the model's identity at its source. A relay reference belongs to the
// local executor and is resolved again from the current authenticated catalog.
type Choice = { source: string; id: string } | { source: string; name: string };
type Model = ModelMenuSource['models'][number];
type DraftModel = { selectedModelSelection: ModelSelection | null; selectedModelName: string | null };
const storageKey = 'jiuwenswarm.lastModelChoice';
const choices = new WeakMap<object, Choice>();

function readChoice(): Choice | undefined {
  const workspace = getWorkspaceContext();
  if (workspace && choices.has(workspace)) return choices.get(workspace);
  try {
    const raw = localStorage.getItem(workspaceStorageKey(storageKey));
    if (!raw) return;
    const choice = JSON.parse(raw);
    if (typeof choice?.source === 'string' && (typeof choice.id === 'string' || typeof choice.name === 'string')) {
      return choice;
    }
  } catch { /* Storage may be unavailable. */ }
}

export function rememberWorkspaceChoice(choice: Choice): void {
  const workspace = getWorkspaceContext();
  if (workspace) choices.set(workspace, choice);
  try {
    localStorage.setItem(workspaceStorageKey(storageKey), JSON.stringify(choice));
  } catch { /* The workspace retains its in-memory preference. */ }
}

export function isNestedPlanModel(model: ModelEntry): boolean {
  return Boolean(model.vendor_key?.trim() && (model.plan === 'coding_plan' || model.plan === 'token_plan'));
}

/** Translate the ID emitted by the picker back to a source-qualified choice. */
export function workspaceChoice(
  location: string, sources: ModelMenuSource[], selection: ModelSelection | string,
): Choice | undefined {
  for (const source of sources) {
    if (source.disabledReason) continue;
    const own = source.id === location;
    const model = source.models.find((row) => typeof selection === 'string'
      ? own && !row.model_id && row.model_name === selection
      : selection.type === 'model' && (own ? row.model_id : row.local_model_id) === selection.id);
    if (model) return model.model_id
      ? { source: source.id, id: model.model_id }
      : { source: source.id, name: model.model_name };
  }
}

function forExecutor(model: Model, own: boolean): DraftModel {
  const id = own ? model.model_id : model.local_model_id;
  return {
    selectedModelSelection: id ? { type: 'model', id } : null,
    selectedModelName: own ? model.model_name : null,
  };
}

/** A failed or pending read cannot establish that the preferred model was removed. */
export function resolveWorkspaceDraft(location: string, sources: ModelMenuSource[]): DraftModel | string {
  const own = sources.find((source) => source.id === location);
  if (!own) return 'errors.MODEL_UNAVAILABLE';
  const permitted = location === 'local'
    ? [own, ...sources.filter((source) => source !== own && source.disabledReason !== 'differentLocation')]
    : [own];
  const choice = readChoice();
  const preferred = permitted.find((source) => source.id === choice?.source);
  if (preferred && choice) {
    if (preferred.disabledReason) return preferred.disabledReason;
    const row = preferred.models.find((model) => 'id' in choice
      ? model.model_id === choice.id
      : !model.model_id && model.model_name === choice.name);
    if (row && (preferred === own || row.local_model_id)) return forExecutor(row, preferred === own);
  }
  for (const source of permitted) {
    if (source.disabledReason) return source.disabledReason;
    const first = source.id === 'local'
      ? source.models.find((row) => row.is_free) ?? source.models.find(isNestedPlanModel) ?? source.models[0]
      : source.models.find((row) => source === own || row.local_model_id);
    if (first) return forExecutor(first, source === own);
  }
  return 'errors.MODEL_UNAVAILABLE';
}
