import type { CronTemplateUI } from '../../types/cron';

// 用于展示已有任务的推送频道（含历史数据可能存在的 tui/wecom/wechat）
export const KNOWN_TARGET_KEYS: readonly string[] = [
  'web',
  'tui',
  'xiaoyi',
  'feishu',
  'dingtalk',
  'whatsapp',
  'wecom',
  'wechat',
];

// 创建/编辑时可选的推送频道：tui/wecom/wechat 已下架（wecom/wechat 见 e12d1952、d57567e4；tui 见 #5747），
// 不在下拉里出现，但已有数据仍按上面 KNOWN_TARGET_KEYS 正常展示
export const SELECTABLE_TARGET_KEYS: readonly string[] = [
  'web',
  'feishu',
  'dingtalk',
  'whatsapp',
];

// 执行超时（秒）上下限，对齐后端 jiuwenswarm/runtime/cron/models.py 的
// normalize_cron_job_timeout_seconds（min 60 / max 72h=259200）与默认 3600。
// 前端留空(null)不下发，后端按默认 3600 生效。
export const CRON_TIMEOUT_MIN_SECONDS = 60;
export const CRON_TIMEOUT_DEFAULT_SECONDS = 3600;
export const CRON_TIMEOUT_MAX_SECONDS = 72 * 60 * 60; // 259200

/** 按间隔调度：分钟单位下限（与管理面/转测文档 PR 7904 对齐） */
export const CRON_INTERVAL_MIN_MINUTES = 5;
/** 按间隔调度：小时单位下限 */
export const CRON_INTERVAL_MIN_HOURS = 1;
/** 历史默认上限。未配置或 meta 读失败时不再使用，面板按不限制处理。 */
export const CRON_DEFAULT_MAX_JOBS_PER_USER = 5;

// 沿用旧 CronPanel/index.tsx 的时区选项列表
export const TIMEZONE_OPTIONS = [
  'Asia/Shanghai',
  'UTC',
  'Asia/Bangkok',
  'Asia/Tokyo',
  'Asia/Seoul',
  'Asia/Singapore',
  'Europe/London',
  'Europe/Paris',
  'America/New_York',
  'America/Los_Angeles',
  'America/Chicago',
];

// 任务模板：后端没有"模板"概念（见 _migration/backend-requests.md），本轮先用前端静态常量，
// 不做后端持久化/用户自定义模板。cron_expr 只是预填的初始值，用户可在"Cron表达式"输入框里改。
// 周字段是 croniter 实测的真实编号：0=周日...6=周六（不是 Quartz 的 1=SUN...7=SAT），见
// cronExprValidation.ts 顶部说明；"工作周报"模板曾按 Quartz 惯例误写成 6（周六），实际描述文案
// 写的是"每周五"，2026-07-14 用户验收发现并订正为 5（周五）。
export const CRON_TEMPLATES: CronTemplateUI[] = [
  {
    id: 'tpl-daily-news',
    icon: 'trend',
    titleKey: 'cron.template.trend.title',
    descriptionKey: 'cron.template.trend.description',
    cronExpr: '0 0 8 * * ? *',
  },
  {
    id: 'tpl-market-watch',
    icon: 'newspaper',
    titleKey: 'cron.template.newspaper.title',
    descriptionKey: 'cron.template.newspaper.description',
    cronExpr: '0 0 12 * * ? *',
  },
  {
    id: 'tpl-weekly-report',
    icon: 'briefcase',
    titleKey: 'cron.template.briefcase.title',
    descriptionKey: 'cron.template.briefcase.description',
    cronExpr: '0 0 18 ? * 5 *',
  },
];
