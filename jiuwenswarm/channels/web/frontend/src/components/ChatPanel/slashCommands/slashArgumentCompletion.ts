export type SlashArgumentCommandMeta = {
  name: string;
  takesArgs?: boolean;
  /** Enterprise command catalog: template-checked args usable on the Web entry. */
  allowed_args?: string[];
};

export type SlashArgSuggestion = {
  kind: 'slashArg';
  commandName: string;
  query: string;
  /** Plain-text offset where the current argument token starts. */
  argumentStart: number;
};

/** Static argument hints used when a personal/legacy catalog omits allowed_args. */
const FALLBACK_SLASH_ARGS: Record<string, readonly string[]> = {
  mcp: ['list', 'show'],
};

/** Available first-level args for a command, filtered by the catalog when present. */
export function getSlashArgumentNames(meta: SlashArgumentCommandMeta | undefined): string[] {
  if (!meta) return [];
  if (Array.isArray(meta.allowed_args)) {
    return meta.allowed_args.map((arg) => String(arg).trim()).filter(Boolean);
  }
  if (!meta.takesArgs) return [];
  return [...(FALLBACK_SLASH_ARGS[meta.name.toLowerCase()] ?? [])];
}

/**
 * Detect a command argument position at the caret:
 * `/mcp `, `/mcp sh`, `hello /mcp sh`.
 */
export function getSlashCommandArgSuggestion(
  beforeText: string,
  commands: readonly SlashArgumentCommandMeta[],
): SlashArgSuggestion | null {
  // contentEditable often stores typed/trailing spaces as NBSP (\u00A0).
  const normalized = beforeText.replace(/\u00A0/g, ' ');
  const match = normalized.match(/(?:^|\s)\/([a-zA-Z][\w-]*)([ \t]+)([^\s]*)$/);
  if (!match) return null;
  const commandName = match[1].toLowerCase();
  const meta = commands.find((command) => command.name.toLowerCase() === commandName);
  if (!meta || getSlashArgumentNames(meta).length === 0) return null;
  const query = match[3] ?? '';
  return {
    kind: 'slashArg',
    commandName,
    query,
    argumentStart: beforeText.length - query.length,
  };
}

export function filterSlashArgumentSuggestions(
  commandName: string,
  commands: readonly SlashArgumentCommandMeta[],
  query: string,
): string[] {
  const meta = commands.find((command) => command.name.toLowerCase() === commandName.toLowerCase());
  const normalizedQuery = query.trim().toLowerCase();
  return getSlashArgumentNames(meta).filter(
    (arg) => !normalizedQuery || arg.toLowerCase().includes(normalizedQuery),
  );
}

/** Replace the current argument token, preserving following text and adding a separator. */
export function getSlashArgumentReplacement(
  text: string,
  caret: number,
  suggestion: SlashArgSuggestion,
  arg: string,
): { start: number; end: number; text: string } {
  const restOfToken = text.slice(caret).match(/^\S*/)?.[0] ?? '';
  const end = caret + restOfToken.length;
  const hasTrailingSpace = /^\s/.test(text.slice(end));
  return {
    start: suggestion.argumentStart,
    end,
    text: `${arg}${hasTrailingSpace ? '' : ' '}`,
  };
}
