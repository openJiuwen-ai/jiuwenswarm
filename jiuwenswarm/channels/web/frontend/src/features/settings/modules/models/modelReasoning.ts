import type {
  ModelReasoningCapability,
  ModelReasoningCatalog,
  ModelReasoningProfile,
  ModelReasoningProtocols,
  ModelReasoningRule,
  VendorPreset,
  VendorPresetMap,
} from '../../../../types';

export const CUSTOM_REASONING_LEVELS = ['off', 'low', 'medium', 'high'];

const OPENAI_TEMPLATES = [
  'openai', 'deepseek', 'zai', 'qwen', 'openrouter', 'together', 'thinking-budget',
];
const ANTHROPIC_TEMPLATES = [
  'anthropic', 'anthropic-deepseek', 'anthropic-zai', 'anthropic-budget', 'anthropic-qwen-budget',
];
const QWEN_BUDGETS = { low: '1024', medium: '4096', high: '8192' };
const BUDGETS: Record<string, Record<string, string>> = {
  'thinking-budget': QWEN_BUDGETS,
  'anthropic-qwen-budget': QWEN_BUDGETS,
  'anthropic-budget': { low: '2048', medium: '8192', high: '16384' },
};

export function customReasoningTemplates(
  protocol: keyof ModelReasoningProtocols,
  level: string,
  selected = '',
): readonly string[] {
  if (protocol === 'anthropic') return level === 'off' ? ['anthropic', 'anthropic-qwen'] : ANTHROPIC_TEMPLATES;
  // Z.ai and DeepSeek have the same disabled request. A token budget cannot disable reasoning.
  const options = level === 'off'
    ? ['openai', 'deepseek', 'qwen', 'openrouter', 'together', 'vllm']
    : OPENAI_TEMPLATES;
  return selected === 'string-thinking' ? [...options, selected] : options;
}

function canonicalTemplate(level: string, template: string): string {
  return level === 'off' && template === 'zai' ? 'deepseek' : template;
}

/** Older drafts used more labels. Preserve the API value so editing an alias cannot change the request. */
export function savedReasoningFields(profile?: ModelReasoningProfile | null) {
  let level = typeof profile?.level === 'string' ? profile.level : '';
  if (level === 'minimal') level = 'low';
  else if (level === 'xhigh' || level === 'max') level = 'high';
  return {
    custom_reasoning_level: level,
    reasoning_template: canonicalTemplate(level, typeof profile?.template === 'string' ? profile.template : ''),
    reasoning_value: typeof profile?.value === 'string' ? profile.value : '',
  };
}

export function fixedReasoningValue(level: string, template: string): string | undefined {
  if (level !== 'off') return undefined;
  if (template === 'deepseek' || template === 'anthropic') return 'disabled';
  if (['qwen', 'together', 'vllm', 'anthropic-qwen'].includes(template)) return 'false';
  return undefined;
}

export function reasoningDefaults(level: string, protocol: keyof ModelReasoningProtocols = 'openai', selected = '') {
  const options = customReasoningTemplates(protocol, level, selected);
  const current = canonicalTemplate(level, selected);
  const template = options.includes(current) ? current : options[0];
  const value = level === 'off' ? fixedReasoningValue(level, template) ?? 'none' : BUDGETS[template]?.[level] ?? level;
  return {
    custom_reasoning_level: level,
    reasoning_template: level ? template : '',
    reasoning_value: value,
  };
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('INVALID_REASONING_CAPABILITY');
  }
  return value as Record<string, unknown>;
}

export function parseReasoningCapability(value: unknown): ModelReasoningCapability {
  const { options, recommended } = record(value);
  if (
    !Array.isArray(options) ||
    !options.every((option) => typeof option === 'string' && option.length > 0 && option.trim() === option) ||
    new Set(options).size !== options.length ||
    !(recommended === null || (typeof recommended === 'string' && options.includes(recommended)))
  ) {
    throw new Error('INVALID_REASONING_CAPABILITY');
  }
  return { options: [...options], recommended };
}

function parseProtocols(value: unknown): ModelReasoningProtocols {
  const protocols = record(value);
  return {
    openai: parseReasoningCapability(protocols.openai),
    ...(protocols.anthropic === undefined ? {} : { anthropic: parseReasoningCapability(protocols.anthropic) }),
  };
}

function parseRequiredProtocols(value: unknown): Required<ModelReasoningProtocols> {
  const protocols = parseProtocols(value);
  if (!protocols.anthropic) throw new Error('INVALID_REASONING_CAPABILITY');
  return { openai: protocols.openai, anthropic: protocols.anthropic };
}

export function parseReasoningCapabilities(value: unknown): Record<string, ModelReasoningProtocols> {
  return Object.fromEntries(
    Object.entries(record(value)).map(([model, capability]) => [model, parseProtocols(capability)]),
  );
}

export function parseReasoningRules(value: unknown): ModelReasoningRule[] {
  if (!Array.isArray(value)) throw new Error('INVALID_REASONING_CAPABILITY');
  return value.map((entry) => {
    const { patterns, capabilities } = record(entry);
    // The current backend catalog uses literal text and '*' only. Do not silently
    // interpret additional fnmatch syntax if a later server changes that contract.
    if (
      !Array.isArray(patterns) ||
      patterns.length === 0 ||
      !patterns.every((pattern) => typeof pattern === 'string' && pattern.length > 0 && !/[?\[\]]/.test(pattern))
    ) {
      throw new Error('INVALID_REASONING_CAPABILITY');
    }
    return { patterns: [...patterns], capabilities: parseRequiredProtocols(capabilities) };
  });
}

export function parseReasoningCatalog(value: unknown): ModelReasoningCatalog {
  const catalog = record(value);
  return {
    protocol_defaults: parseRequiredProtocols(catalog.protocol_defaults),
    model_fallbacks: parseReasoningRules(catalog.model_fallbacks),
  };
}

function matchesPattern(model: string, pattern: string): boolean {
  const characters = Array.from(model);
  let matches = [true, ...characters.map(() => false)];
  for (const token of pattern) {
    const next = [token === '*' && matches[0]];
    for (let index = 0; index < characters.length; index += 1) {
      next.push(token === '*' ? next[index] || matches[index + 1] : matches[index] && token === characters[index]);
    }
    matches = next;
  }
  return matches[characters.length];
}

export function resolveModelReasoning(
  catalog: VendorPresetMap,
  preset: VendorPreset | undefined,
  modelName: string,
  protocol: keyof ModelReasoningProtocols,
): ModelReasoningCapability | null {
  if (!catalog.reasoning || !modelName.trim()) return null;
  const exact = preset?.reasoning_capabilities[modelName.trim()]?.[protocol];
  if (exact) return exact;

  const model = modelName.trim().toLowerCase();
  // Match the core implementation: provider rules use the full model name only.
  const providerRule = preset?.reasoning_rules.find((rule) =>
    rule.patterns.some((pattern) => matchesPattern(model, pattern)),
  );
  if (providerRule) return providerRule.capabilities[protocol];

  const shortName = model.slice(model.lastIndexOf('/') + 1);
  const modelRule = catalog.reasoning.model_fallbacks.find((rule) =>
    rule.patterns.some((pattern) => matchesPattern(model, pattern) || matchesPattern(shortName, pattern)),
  );
  return modelRule?.capabilities[protocol] ?? null;
}

export function buildReasoningOptions(
  capability: ModelReasoningCapability,
  defaultLabel: string,
  resolveLabel: (value: string) => string = (value) => value,
) {
  if (capability.options.length === 0) return [];
  return [
    { value: '', label: defaultLabel },
    ...capability.options.map((value) => ({ value, label: resolveLabel(value) })),
  ];
}

export function isReasoningLevelSupported(level: string, capability: ModelReasoningCapability): boolean {
  return level === '' || capability.options.includes(level);
}
