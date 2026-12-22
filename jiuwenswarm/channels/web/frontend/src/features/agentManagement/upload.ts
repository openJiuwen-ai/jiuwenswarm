// 统一资产包契约仅 .zip（assets.stage_local / upload-temp / assets.import 同一
// 判定），桌面与浏览器通道一致；历史上桌面通道曾额外放行 .tar(.gz)。
const AGENT_ARCHIVE_EXTENSIONS = ['.zip'] as const;
const AGENT_GROUP_ARCHIVE_EXTENSIONS = ['.zip'] as const;

export function isAgentUploadFilename(name: string): boolean {
  const lower = name.toLowerCase();
  return AGENT_ARCHIVE_EXTENSIONS.some((extension) => lower.endsWith(extension));
}

export function extractRpcErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim();
  }
  if (error && typeof error === 'object' && 'payload' in error) {
    const payload = (error as { payload?: unknown }).payload;
    if (payload && typeof payload === 'object') {
      const apiError = (payload as { error?: unknown }).error;
      if (typeof apiError === 'string' && apiError.trim()) {
        return apiError.trim();
      }
    }
  }
  return fallback;
}

export function mapLocalPackageImportError(
  message: string,
  translate: (key: string) => string,
  keys: {
    readme: string;
    manifest: string;
    persona?: string;
    skillPathNotRelative?: string;
    alreadyInstalled?: string;
  },
): string {
  const text = message.trim();
  if (!text) return message;
  if (/missing README\.md/i.test(text)) {
    return translate(keys.readme);
  }
  if (/missing\/corrupt manifest\.json/i.test(text) || /\bmust contain (?:a )?manifest\.json\b/i.test(text)) {
    return translate(keys.manifest);
  }
  if (keys.persona && /persona/i.test(text)) {
    return translate(keys.persona);
  }
  if (
    keys.skillPathNotRelative
    && /(?:agent_template|agent_group|plugin) skill dir must be package-relative/i.test(text)
  ) {
    return translate(keys.skillPathNotRelative);
  }
  if (keys.alreadyInstalled && /already (?:installed|active)/i.test(text)) {
    return translate(keys.alreadyInstalled);
  }
  return message;
}

export function isAgentGroupUploadFilename(name: string): boolean {
  const lower = name.toLowerCase();
  return AGENT_GROUP_ARCHIVE_EXTENSIONS.some(extension => lower.endsWith(extension));
}
