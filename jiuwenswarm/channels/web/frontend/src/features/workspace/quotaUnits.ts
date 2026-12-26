/**
 * 工作区配额单位（对齐管理面 WorkspaceQuotaPolicyTab 自定义配额）。
 * 表单：数值 + 单位；展示：优先可读的二进制单位并保留足够精度。
 */

export const QUOTA_UNITS = ['TiB', 'GiB', 'MiB', 'KiB', 'B'] as const;
export type QuotaUnit = (typeof QUOTA_UNITS)[number];

export const UNIT_FACTOR: Record<QuotaUnit, number> = {
  B: 1,
  KiB: 1024,
  MiB: 1024 ** 2,
  GiB: 1024 ** 3,
  TiB: 1024 ** 4,
};

const GIB = UNIT_FACTOR.GiB;

/** 表单金额最多保留的小数位数。 */
export const QUOTA_AMOUNT_MAX_FRACTION_DIGITS = 2;

/**
 * 限制配额输入：只允许非负数字，最多 2 位小数；保留中间态（如 "10."）。
 */
export function sanitizeQuotaAmountInput(raw: string): string {
  const cleaned = raw.replace(/[^\d.]/g, '');
  if (!cleaned) return '';
  const dot = cleaned.indexOf('.');
  if (dot < 0) return cleaned;
  const intPart = cleaned.slice(0, dot).replace(/\./g, '') || '0';
  const fracPart = cleaned
    .slice(dot + 1)
    .replace(/\./g, '')
    .slice(0, QUOTA_AMOUNT_MAX_FRACTION_DIGITS);
  // 允许刚输入小数点：如 "10."
  if (cleaned.endsWith('.') && fracPart.length === 0) return `${intPart}.`;
  return fracPart.length > 0 ? `${intPart}.${fracPart}` : intPart;
}

/** 将数值格式化为最多 2 位小数的表单金额（去掉尾随 0）。 */
export function formatQuotaAmountValue(value: number): string {
  if (!Number.isFinite(value) || value < 0) return '';
  if (value === 0) return '0';
  if (Number.isInteger(value)) return String(value);
  const rounded =
    Math.round(value * 10 ** QUOTA_AMOUNT_MAX_FRACTION_DIGITS) /
    10 ** QUOTA_AMOUNT_MAX_FRACTION_DIGITS;
  // 极小正数四舍五入成 0 时抬到最小步进，避免可读回填变成 0
  if (rounded === 0 && value > 0) {
    return (1 / 10 ** QUOTA_AMOUNT_MAX_FRACTION_DIGITS).toFixed(
      QUOTA_AMOUNT_MAX_FRACTION_DIGITS,
    );
  }
  return String(rounded);
}

/** 将「数值 + 单位」转为字节；无效时返回 null。 */
export function bytesFromAmountUnit(amount: string | number, unit: QuotaUnit): number | null {
  const value = typeof amount === 'number' ? amount : Number(amount);
  if (!Number.isFinite(value) || value < 0) return null;
  if (value === 0) return 0;
  const bytes = Math.round(value * UNIT_FACTOR[unit]);
  return bytes >= 0 ? bytes : null;
}

/** 可读回填：最多 2 位小数并去掉尾随 0。 */
function readableAmountForUnit(bytes: number, unit: QuotaUnit): string {
  return formatQuotaAmountValue(bytes / UNIT_FACTOR[unit]);
}

/** 精确或两位小数且误差 ≤1 字节的表示；否则 null。 */
function exactAmountUnit(
  bytes: number,
  unit: QuotaUnit,
): { amount: string; unit: QuotaUnit } | null {
  const factor = UNIT_FACTOR[unit];
  const value = bytes / factor;
  if (value < 1 && unit !== 'B') return null;
  if (Number.isInteger(value)) {
    return { amount: String(value), unit };
  }
  const rounded = Math.round(value * 100) / 100;
  if (rounded >= 1 && Math.abs(Math.round(rounded * factor) - bytes) <= 1) {
    return { amount: String(rounded), unit };
  }
  return null;
}

/**
 * 从字节反推适合表单回填的数值与单位。
 * ≥1 GiB 时优先 TiB/GiB（与 formatQuotaBytes 同口径），避免落到巨大的 KiB/B；
 * 凑不出近精确表示时用 GiB 两位小数；更小配额再尝试 MiB/KiB，B 仅兜底。
 */
export function amountUnitFromBytes(bytes: number): { amount: string; unit: QuotaUnit } {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return { amount: '', unit: 'GiB' };
  }
  if (bytes >= GIB) {
    return (
      exactAmountUnit(bytes, 'TiB')
      ?? exactAmountUnit(bytes, 'GiB')
      ?? { amount: readableAmountForUnit(bytes, 'GiB'), unit: 'GiB' }
    );
  }
  return (
    exactAmountUnit(bytes, 'MiB')
    ?? exactAmountUnit(bytes, 'KiB')
    ?? exactAmountUnit(bytes, 'B')
    ?? { amount: String(Math.round(bytes)), unit: 'B' }
  );
}

/** Pick the largest input unit that preserves the exact byte count on submission. */
export function exactQuotaInputFromBytes(bytes: number): { amount: string; unit: QuotaUnit } {
  if (Number.isInteger(bytes) && bytes > 0) {
    for (const unit of QUOTA_UNITS) {
      const input = exactAmountUnit(bytes, unit);
      if (input && bytesFromAmountUnit(input.amount, unit) === bytes) {
        return input;
      }
    }
  }
  return { amount: '', unit: 'GiB' };
}

/**
 * 配额展示：≥1 GiB 时固定用 GiB 并保留足够小数，避免 10240 与 10240.1 都显示成 10 TB。
 */
export function formatQuotaBytes(bytes: number | null | undefined): string {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n === 0) return '0 B';
  const gib = n / GIB;
  if (gib >= 1) {
    if (Math.abs(gib - Math.round(gib)) < 1e-9) return `${Math.round(gib)} GiB`;
    const text = gib.toFixed(3).replace(/\.?0+$/, '');
    return `${text} GiB`;
  }
  const { amount, unit } = amountUnitFromBytes(n);
  return amount ? `${amount} ${unit}` : '—';
}
