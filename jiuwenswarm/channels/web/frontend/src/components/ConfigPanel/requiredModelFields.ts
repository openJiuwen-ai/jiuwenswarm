import type { ModelEntry } from "../../types";

export const REQUIRED_MODEL_FIELDS = ["api_base", "api_key", "model", "model_provider"] as const;
export const REQUIRED_MODEL_FIELD_SET = new Set<string>(REQUIRED_MODEL_FIELDS);

const OPENAI_ACCOUNT_PROVIDER = "OpenAIAccount";

function isOpenAIAccountProvider(provider?: string): boolean {
  return (provider || "").trim().toLowerCase() === OPENAI_ACCOUNT_PROVIDER.toLowerCase();
}

const MODEL_ENTRY_FIELD_BY_REQUIRED_KEY: Record<(typeof REQUIRED_MODEL_FIELDS)[number], keyof ModelEntry> = {
  api_base: "api_base",
  api_key: "api_key",
  model: "model_name",
  model_provider: "model_provider",
};

/**
 * 计算缺失的必填模型字段。
 *
 * 扁平 legacy 字段（draftValues）有值时以其为准；为空时回退到默认模型卡片
 * （与面板 `getDefaultModelIndex` 一致：首个 `is_default === true` 的卡片，
 * 找不到再回退首条），两者都为空才判定缺失。
 */
export function findMissingRequiredModelFields(
  draftValues: Record<string, string>,
  draftModels: ModelEntry[],
): string[] {
  return REQUIRED_MODEL_FIELDS.filter((key) => {
    if ((draftValues[key] ?? "").trim()) {
      return false;
    }
    const primary = draftModels.find((m) => m.is_default === true) ?? draftModels[0];
    const provider = (draftValues.model_provider ?? "").trim() || primary?.model_provider || "";
    if (key === "api_key" && isOpenAIAccountProvider(provider)) {
      return false;
    }
    if (!primary) {
      return true;
    }
    const field = MODEL_ENTRY_FIELD_BY_REQUIRED_KEY[key];
    return !String(primary[field] ?? "").trim();
  });
}
