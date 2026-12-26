import type { ModelEntry } from '../../types';

/**
 * 登录送的免费模型没有 model_id，只能按 model_name 选。与用户自配模型同名时，后端
 * models.list 把免费的那条下发成 `<name>#login`（common/login_model_name.py），裸名归自配模型。
 */
const LOGIN_MODEL_NAME_SUFFIX = '#login';

/** 去掉选择名后缀，得到真正的模型名，仅用于展示。 */
export function stripLoginModelSuffix(name: string): string {
  return name.endsWith(LOGIN_MODEL_NAME_SUFFIX) ? name.slice(0, -LOGIN_MODEL_NAME_SUFFIX.length) : name;
}

/**
 * 按保存下来的选择名找目录条目。自配的同名模型删掉后，免费条目变回裸名，之前存下的
 * `<name>#login` 仍要认得它；反过来绝不能落到自配模型上，否则会用用户自己的 Key 计费。
 */
export function findModelBySelectionName(models: ModelEntry[], name: string | null | undefined): ModelEntry | undefined {
  if (!name) return undefined;
  const exact = models.find((model) => model.model_name === name);
  if (exact) return exact;
  const bareName = stripLoginModelSuffix(name);
  return bareName === name
    ? undefined
    : models.find((model) => model.is_free === true && model.model_name === bareName);
}
