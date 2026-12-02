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

/** 将「数值 + 单位」转为字节；无效时返回 null。 */
export function bytesFromAmountUnit(amount: string | number, unit: QuotaUnit): number | null {
  const value = typeof amount === 'number' ? amount : Number(amount);
  if (!Number.isFinite(value) || value < 0) return null;
  if (value === 0) return 0;
  const bytes = Math.round(value * UNIT_FACTOR[unit]);
  return bytes >= 0 ? bytes : null;
}

/** 从字节反推适合表单回填的数值与单位（对齐管理面 customOf）。 */
export function amountUnitFromBytes(bytes: number): { amount: string; unit: QuotaUnit } {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return { amount: '', unit: 'GiB' };
  }
  for (const unit of QUOTA_UNITS) {
    const factor = UNIT_FACTOR[unit];
    const value = bytes / factor;
    if (value < 1 && unit !== 'B') continue;
    if (Number.isInteger(value)) {
      return { amount: String(value), unit };
    }
    const rounded = Math.round(value * 100) / 100;
    if (rounded >= 1 && Math.abs(Math.round(rounded * factor) - bytes) <= 1) {
      return { amount: String(rounded), unit };
    }
  }
  return { amount: String(bytes), unit: 'B' };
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
