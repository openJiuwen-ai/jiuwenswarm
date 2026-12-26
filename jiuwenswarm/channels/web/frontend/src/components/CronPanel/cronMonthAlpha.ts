// 月字段（MON）英文缩写 <-> 数字 归一化，供 cronExprValidation.ts（合法性校验）使用。
//
// 映射取自 croniter 的 MONTH_ALPHAS（jan=1...dec=12），大小写不敏感，与后端
// `croniter.is_valid(..., second_at_beginning=True)` 的接受范围一致。用词边界（\b...\b）
// 匹配，英文全称（如 JANUARY）不会命中，仍按非法值处理。
const MONTH_ALPHA_TO_NUM: Record<string, string> = {
  jan: '1',
  feb: '2',
  mar: '3',
  apr: '4',
  may: '5',
  jun: '6',
  jul: '7',
  aug: '8',
  sep: '9',
  oct: '10',
  nov: '11',
  dec: '12',
};
const MONTH_ALPHA_PATTERN = /\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b/gi;

export function normalizeMonthAlphas(value: string): string {
  return value.replace(MONTH_ALPHA_PATTERN, (match) => MONTH_ALPHA_TO_NUM[match.toLowerCase()]);
}
