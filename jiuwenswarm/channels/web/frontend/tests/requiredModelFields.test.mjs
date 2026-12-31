import assert from "node:assert/strict";
import test from "node:test";

import {
  REQUIRED_MODEL_FIELDS,
  findMissingRequiredModelFields,
} from "../node_modules/.cache/required-model-fields/components/ConfigPanel/requiredModelFields.js";

const flatComplete = {
  api_base: "https://api.example.com/v1",
  api_key: "sk-test",
  model: "gpt-4o",
  model_provider: "OpenAI",
};

const cardComplete = {
  model_name: "gpt-4o",
  api_base: "https://api.example.com/v1",
  api_key: "sk-test",
  model_provider: "OpenAI",
};

test("flat legacy fields complete -> no missing fields", () => {
  assert.deepEqual(findMissingRequiredModelFields(flatComplete, []), []);
});

test("flat fields empty falls back to first model card", () => {
  assert.deepEqual(findMissingRequiredModelFields({}, [cardComplete]), []);
});

test("flat fields and model cards both empty -> all required fields missing", () => {
  assert.deepEqual(findMissingRequiredModelFields({}, []), [...REQUIRED_MODEL_FIELDS]);
});

test("model card fallback reports the field that is actually empty", () => {
  assert.deepEqual(
    findMissingRequiredModelFields({}, [{ ...cardComplete, api_key: "" }]),
    ["api_key"],
  );
  assert.deepEqual(
    findMissingRequiredModelFields({}, [{ ...cardComplete, model_name: "  " }]),
    ["model"],
  );
});

test("openai account provider does not require api_key on either path", () => {
  assert.deepEqual(
    findMissingRequiredModelFields(
      { ...flatComplete, model_provider: "OpenAIAccount", api_key: "" },
      [],
    ),
    [],
  );
  assert.deepEqual(
    findMissingRequiredModelFields(
      {},
      [{ ...cardComplete, model_provider: "OpenAIAccount", api_key: "" }],
    ),
    [],
  );
});

test("flat value wins over model card and partial flat values are completed by the card", () => {
  assert.deepEqual(
    findMissingRequiredModelFields(
      { model: "flat-model" },
      [cardComplete],
    ),
    [],
  );
  assert.deepEqual(
    findMissingRequiredModelFields(
      { api_base: "https://flat.example.com/v1" },
      [{ ...cardComplete, model_provider: "" }],
    ),
    ["model_provider"],
  );
});

test("fallback checks the first is_default card, not the first card", () => {
  const nonDefaultFirst = [
    { ...cardComplete, model_name: "first-non-default", is_default: false, model_provider: "" },
    { ...cardComplete, model_name: "default-second", is_default: true },
  ];
  // 默认项在第二位且字段完整：不应被第 0 条缺 provider 误拦
  assert.deepEqual(findMissingRequiredModelFields({}, nonDefaultFirst), []);

  // 默认项在第二位且缺字段：必须被检出，不能被第 0 条的完整字段掩盖
  const defaultMissing = [
    { ...cardComplete, model_name: "first-non-default", is_default: false },
    { ...cardComplete, model_name: "default-second", is_default: true, model_provider: "" },
  ];
  assert.deepEqual(findMissingRequiredModelFields({}, defaultMissing), ["model_provider"]);
});
