import type { CronSchedule } from '../../types/cron';
import { CRON_INTERVAL_MIN_HOURS, CRON_INTERVAL_MIN_MINUTES } from './constants';
import { normalizeMonthAlphas } from './cronMonthAlpha';
import { normalizeWeekAlphas } from './cronWeekAlpha';

// schedule ⇄ cron_expr（7段式：秒 分 时 日 月 周 年，croniter 语法）双向转换。
// 星期字段用 croniter 实测出的真实编号：0=周日...6=周六（不是 Quartz 的 1=SUN），见 plan.md §2.3.1。
// 6 种模式各自占据互不冲突的字段形状（是否有步长/日或月是否具体/年是否固定），可以无损双向转换；
// 匹配不到任何一种形状的表达式（比如 Agent 工具/TUI 建的、或日周字段同时给了具体值的）返回 null，
// 调用方应当回退展示"Cron表达式"原文，不强行拆解。

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

function parseTime(time: string | undefined): { h: number; m: number } | null {
  if (!time) return null;
  const match = time.match(/^(\d{1,2}):(\d{1,2})$/);
  if (!match) return null;
  const h = Number(match[1]);
  const m = Number(match[2]);
  if (h < 0 || h > 23 || m < 0 || m > 59) return null;
  return { h, m };
}

function isWildcard(field: string): boolean {
  return field === '*' || field === '?';
}

/** field 是单个具体整数（不含逗号/区间/步长），返回该数字；否则 null */
function parseSingleInt(field: string): number | null {
  if (!/^\d+$/.test(field)) return null;
  return Number(field);
}

/** field 是逗号分隔的整数列表（不含区间/步长），返回排序去重后的数组；否则 null */
function parseIntList(field: string): number[] | null {
  const parts = field.split(',');
  const nums: number[] = [];
  for (const p of parts) {
    if (!/^\d+$/.test(p)) return null;
    nums.push(Number(p));
  }
  if (nums.length === 0) return null;
  return Array.from(new Set(nums)).sort((a, b) => a - b);
}

/**
 * field 是"每月第几周的星期几"形状（`{dow}#{1-5}` 或 `L{dow}`，逗号分隔多个星期几），
 * 且所有段用的是同一个"第几周"（不支持混用，见 plan.md §2.3.8 第3点）；否则 null。
 */
function parseMonthlyWeekdayField(field: string): { weekdays: number[]; weekOfMonth: number | 'L' } | null {
  const parts = field.split(',');
  const weekdays: number[] = [];
  let weekOfMonth: number | 'L' | null = null;
  for (const p of parts) {
    const hashMatch = p.match(/^(\d)#([1-5])$/);
    const lastMatch = p.match(/^L(\d)$/);
    if (hashMatch) {
      const dow = Number(hashMatch[1]);
      const n = Number(hashMatch[2]);
      if (dow > 6) return null;
      if (weekOfMonth === null) weekOfMonth = n;
      else if (weekOfMonth !== n) return null;
      weekdays.push(dow);
    } else if (lastMatch) {
      const dow = Number(lastMatch[1]);
      if (dow > 6) return null;
      if (weekOfMonth === null) weekOfMonth = 'L';
      else if (weekOfMonth !== 'L') return null;
      weekdays.push(dow);
    } else {
      return null;
    }
  }
  if (weekOfMonth === null || weekdays.length === 0) return null;
  return { weekdays: Array.from(new Set(weekdays)).sort((a, b) => a - b), weekOfMonth };
}

export function scheduleToCronExpr(schedule: CronSchedule): string {
  const second = schedule.second ?? 0;
  switch (schedule.kind) {
    case 'daily': {
      const t = parseTime(schedule.time);
      if (!t) return '';
      return `${second} ${t.m} ${t.h} * * ? *`;
    }
    case 'weekly': {
      const t = parseTime(schedule.time);
      if (!t || !schedule.weekdays || schedule.weekdays.length === 0) return '';
      const days = Array.from(new Set(schedule.weekdays)).sort((a, b) => a - b).join(',');
      return `${second} ${t.m} ${t.h} ? * ${days} *`;
    }
    case 'monthly': {
      const t = parseTime(schedule.time);
      if (!t || schedule.day === undefined) return '';
      return `${second} ${t.m} ${t.h} ${schedule.day} * ? *`;
    }
    case 'monthlyWeekday': {
      const t = parseTime(schedule.time);
      if (!t || !schedule.weekdays || schedule.weekdays.length === 0 || schedule.weekOfMonth === undefined) return '';
      const days = Array.from(new Set(schedule.weekdays)).sort((a, b) => a - b)
        .map((d) => (schedule.weekOfMonth === 'L' ? `L${d}` : `${d}#${schedule.weekOfMonth}`))
        .join(',');
      return `${second} ${t.m} ${t.h} ? * ${days} *`;
    }
    case 'yearly': {
      const t = parseTime(schedule.time);
      if (!t || !schedule.month || !schedule.day) return '';
      return `${second} ${t.m} ${t.h} ${schedule.day} ${schedule.month} ? *`;
    }
    case 'interval': {
      const days = schedule.weekdays && schedule.weekdays.length > 0
        ? Array.from(new Set(schedule.weekdays)).sort((a, b) => a - b).join(',')
        : '*';
      // 显式判断而不是 `!schedule.everyMinutes`/`!schedule.everyHours`：0 和 undefined 在语义上
      // 都是"无效间隔"。分钟/小时下限见 constants.ts（PR 7904）。
      if (schedule.intervalUnit === 'minutes') {
        if (
          schedule.everyMinutes === undefined ||
          schedule.everyMinutes < CRON_INTERVAL_MIN_MINUTES
        ) {
          return '';
        }
        return `${second} */${schedule.everyMinutes} * * * ${days} *`;
      }
      if (
        schedule.everyHours === undefined ||
        schedule.everyHours < CRON_INTERVAL_MIN_HOURS
      ) {
        return '';
      }
      return `${second} 0 */${schedule.everyHours} * * ${days} *`;
    }
    case 'once': {
      const t = parseTime(schedule.time);
      if (!t || !schedule.date) return '';
      const m = schedule.date.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
      if (!m) return '';
      const [, y, mo, d] = m;
      return `${second} ${t.m} ${t.h} ${Number(d)} ${Number(mo)} ? ${y}`;
    }
    default:
      return '';
  }
}

export function cronExprToSchedule(expr: string): CronSchedule | null {
  const parts = expr.trim().split(/\s+/);
  if (parts.length !== 7) return null;
  const [secondField, ...fields] = parts;
  const second = parseSingleInt(secondField);
  if (second === null || second > 59) return null;
  const schedule = parseScheduleFields(fields);
  // 周期、间隔和单次表单都精确到分钟。把原有秒数带回表达式，包括工具创建的单次任务。
  if (schedule && second !== 0) schedule.second = second;
  return schedule;
}

function parseScheduleFields([minute, hour, day, monthRaw, weekRaw, year]: string[]): CronSchedule | null {
  // 月字段与周字段一样可能带英文缩写（JAN-DEC，大小写不敏感）。校验通过后要在这里解析成
  // 可视化表单，如果不先归一化，parseSingleInt(month) 对 JAN 返回 null，编辑已有任务时会
  // 退回"Cron表达式"原文 tab，列表的"计划于"也只剩原始表达式。
  const month = normalizeMonthAlphas(monthRaw);
  // 周字段可能带英文缩写（SUN/MON/.../SAT，大小写不敏感，见 cronExprValidation.ts 里
  // isValidWeekField 的同款归一化——bugfix 2026072401/bug010 第 4 轮：cron 表达式校验那边已经
  // 支持缩写、能创建成功，但这里解析成"周期/按间隔/单次"可视化表单时如果不归一化，
  // parseIntList/parseMonthlyWeekdayField 只认纯数字，会把 MON 当成无法识别，导致可视化 Tab
  // 显示不出对应的星期选项）。先归一化成数字，下面的解析逻辑不用再改。
  const week = normalizeWeekAlphas(weekRaw);

  const min = parseSingleInt(minute);
  const hr = parseSingleInt(hour);

  // once：年份是固定值
  if (!isWildcard(year)) {
    const y = parseSingleInt(year);
    const d = parseSingleInt(day);
    const mo = parseSingleInt(month);
    if (y === null || d === null || mo === null || hr === null || min === null) return null;
    if (!isWildcard(week)) return null;
    return { kind: 'once', time: `${pad2(hr)}:${pad2(min)}`, date: `${y}-${pad2(mo)}-${pad2(d)}` };
  }

  // interval：小时字段带步长（每N小时）；低于 CRON_INTERVAL_MIN_HOURS 不当作结构化间隔
  if (hour.startsWith('*/')) {
    if (minute !== '0') return null;
    const n = parseSingleInt(hour.slice(2));
    if (n === null || n < CRON_INTERVAL_MIN_HOURS || !isWildcard(day) || month !== '*') {
      return null;
    }
    if (isWildcard(week)) {
      return { kind: 'interval', intervalUnit: 'hours', everyHours: n };
    }
    const days = parseIntList(week);
    if (!days) return null;
    return { kind: 'interval', intervalUnit: 'hours', everyHours: n, weekdays: days };
  }

  // interval：分钟字段带步长、小时字段通配（每N分钟）
  // 低于 CRON_INTERVAL_MIN_MINUTES 的步长不当作「按间隔」结构化，返回 null 让调用方
  // 留在「Cron表达式」tab 保留原文，避免切到按间隔后被 scheduleToCronExpr 静默清空。
  if (minute.startsWith('*/') && hour === '*') {
    const n = parseSingleInt(minute.slice(2));
    if (n === null || n < CRON_INTERVAL_MIN_MINUTES || !isWildcard(day) || month !== '*') {
      return null;
    }
    if (isWildcard(week)) {
      return { kind: 'interval', intervalUnit: 'minutes', everyMinutes: n };
    }
    const days = parseIntList(week);
    if (!days) return null;
    return { kind: 'interval', intervalUnit: 'minutes', everyMinutes: n, weekdays: days };
  }

  if (hr === null || min === null) return null;
  const time = `${pad2(hr)}:${pad2(min)}`;

  // 日字段通配、周字段非通配：先试"每月第几周星期几"形状，再试普通"每周"形状
  if (isWildcard(day) && month === '*' && !isWildcard(week)) {
    const monthlyWeekday = parseMonthlyWeekdayField(week);
    if (monthlyWeekday) {
      return { kind: 'monthlyWeekday', time, weekdays: monthlyWeekday.weekdays, weekOfMonth: monthlyWeekday.weekOfMonth };
    }
    const days = parseIntList(week);
    if (!days) return null;
    return { kind: 'weekly', time, weekdays: days };
  }

  // daily：日、月、周都通配
  if (isWildcard(day) && month === '*' && isWildcard(week)) {
    return { kind: 'daily', time };
  }

  // monthly：日字段是具体数字或 'L'，月字段通配
  if ((day === 'L' || parseSingleInt(day) !== null) && month === '*' && isWildcard(week)) {
    return { kind: 'monthly', time, day: day === 'L' ? 'L' : Number(day) };
  }

  // yearly：日、月字段都是具体数字
  const d = parseSingleInt(day);
  const mo = parseSingleInt(month);
  if (d !== null && mo !== null && isWildcard(week)) {
    return { kind: 'yearly', time, day: d, month: mo };
  }

  return null;
}

type WallClockParts = {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
};

function readZonedWallClockParts(ms: number, timezone: string): WallClockParts {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: timezone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date(ms));
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? '0');
  return {
    year: get('year'),
    month: get('month'),
    day: get('day'),
    hour: get('hour'),
    minute: get('minute'),
    second: get('second'),
  };
}

/**
 * 给定时区当前的墙钟时间，默认精确到分钟，校验已有触发秒数时可精确到秒。
 * 用来跟"单次"排班的 date+time 做字符串比较——两者都是零填充的 ISO 前缀，
 * 按字典序比较等价于按时间先后比较，不需要引入日期库做时区换算。
 * 用 hourCycle: 'h23' 而不是 hour12: false，避免个别引擎在午夜把小时格式化成 "24" 而不是 "00"。
 */
export function nowWallClock(timezone: string, includeSeconds = false): string {
  const parts = readZonedWallClockParts(Date.now(), timezone);
  const pad = (n: number) => String(n).padStart(2, '0');
  const minute = `${parts.year}-${pad(parts.month)}-${pad(parts.day)}T${pad(parts.hour)}:${pad(parts.minute)}`;
  return includeSeconds ? `${minute}:${pad(parts.second)}` : minute;
}

/**
 * Convert a wall-clock date/time in ``timezone`` to Unix seconds.
 * Host timezone must not affect the result (GitCode #5610).
 */
export function wallClockToEpochSeconds(date: string, time: string, timezone: string): number {
  if (!date || !time) return 0;
  const dateMatch = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date.trim());
  const timeMatch = /^(\d{2}):(\d{2})$/.exec(time.trim());
  if (!dateMatch || !timeMatch) return 0;
  const year = Number(dateMatch[1]);
  const month = Number(dateMatch[2]);
  const day = Number(dateMatch[3]);
  const hour = Number(timeMatch[1]);
  const minute = Number(timeMatch[2]);
  if (![year, month, day, hour, minute].every((n) => Number.isFinite(n))) return 0;

  // Guess the instant as if the wall clock were UTC, then correct by the
  // difference between that guess's zoned wall clock and the desired one.
  let instant = Date.UTC(year, month - 1, day, hour, minute, 0);
  for (let i = 0; i < 3; i += 1) {
    const parts = readZonedWallClockParts(instant, timezone);
    const asUtc = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
    const wanted = Date.UTC(year, month - 1, day, hour, minute, 0);
    const delta = wanted - asUtc;
    if (delta === 0) break;
    instant += delta;
  }
  return Math.floor(instant / 1000);
}

/** Format Unix seconds as YYYY-MM-DD / HH:mm wall clock in ``timezone``. */
export function epochSecondsToWallClock(
  epochSeconds: number | null | undefined,
  timezone: string,
): { date: string; time: string } {
  if (!epochSeconds || !Number.isFinite(epochSeconds)) return { date: '', time: '' };
  const parts = readZonedWallClockParts(epochSeconds * 1000, timezone);
  if (!Number.isFinite(parts.year) || parts.year <= 0) return { date: '', time: '' };
  const pad = (n: number) => String(n).padStart(2, '0');
  return {
    date: `${parts.year}-${pad(parts.month)}-${pad(parts.day)}`,
    time: `${pad(parts.hour)}:${pad(parts.minute)}`,
  };
}

/** "单次"排班的日期+时间是否已经过去（按 schedule 所在时区的当前墙钟时间比较）。 */
export function isOnceScheduleExpired(schedule: CronSchedule, timezone: string): boolean {
  if (schedule.kind !== 'once' || !schedule.date || !schedule.time) return false;
  return `${schedule.date}T${schedule.time}:${pad2(schedule.second ?? 0)}` <= nowWallClock(timezone, true);
}

type TFn = (key: string, options?: Record<string, unknown>) => string;

// 星期真实编号（0=周日...6=周六）→ i18n key 后缀，供拼接"每周一、三、五"这样的摘要文案用
const WEEKDAY_KEY_BY_VALUE: Record<number, string> = {
  0: 'sun', 1: 'mon', 2: 'tue', 3: 'wed', 4: 'thu', 5: 'fri', 6: 'sat',
};

function joinWeekdays(weekdays: number[], t: TFn): string {
  return weekdays
    .map((d) => t(`cron.schedule.weekday.${WEEKDAY_KEY_BY_VALUE[d]}`))
    .join(t('cron.schedule.listSeparator'));
}

/**
 * 把结构化 schedule 转成人类可读的摘要文案（"每天 09:30"这种），用于任务列表"计划于"列展示，
 * 替代直接显示 7 段式 cron_expr 原文——原文对普通用户来说太不直观了。
 * 只有 index.tsx 的 cronExprToSchedule(job.cronExpr) 解析成功时才调用这个函数；
 * 解析不出来的（非 6 种模式生成的表达式）由调用方自行回退展示 cron_expr 原文。
 */
export function summarizeSchedule(schedule: CronSchedule, t: TFn): string {
  switch (schedule.kind) {
    case 'daily':
      return t('cron.schedule.summary.daily', { time: schedule.time ?? '' });
    case 'weekly':
      return t('cron.schedule.summary.weekly', {
        days: joinWeekdays(schedule.weekdays ?? [], t),
        time: schedule.time ?? '',
      });
    case 'monthly':
      return t('cron.schedule.summary.monthly', {
        // "每月" + "月末最后一天" 会重复"月"字，摘要场景下用更短的"月末"
        day: schedule.day === 'L' ? t('cron.schedule.summary.lastDay') : t('cron.schedule.dayOption', { day: schedule.day }),
        time: schedule.time ?? '',
      });
    case 'monthlyWeekday':
      return t('cron.schedule.summary.monthlyWeekday', {
        weekOfMonth: t(`cron.schedule.weekOfMonth.${schedule.weekOfMonth === 'L' ? 'last' : schedule.weekOfMonth}`),
        days: joinWeekdays(schedule.weekdays ?? [], t),
        time: schedule.time ?? '',
      });
    case 'yearly':
      return t('cron.schedule.summary.yearly', {
        month: schedule.month ?? '',
        day: schedule.day ?? '',
        time: schedule.time ?? '',
      });
    case 'interval': {
      const isMinutes = schedule.intervalUnit === 'minutes';
      const n = isMinutes ? schedule.everyMinutes ?? 1 : schedule.everyHours ?? 1;
      const withWeekdaysKey = isMinutes ? 'cron.schedule.summary.intervalMinutesWithWeekdays' : 'cron.schedule.summary.intervalWithWeekdays';
      const plainKey = isMinutes ? 'cron.schedule.summary.intervalMinutes' : 'cron.schedule.summary.interval';
      return schedule.weekdays && schedule.weekdays.length > 0
        ? t(withWeekdaysKey, { n, days: joinWeekdays(schedule.weekdays, t) })
        : t(plainKey, { n });
    }
    case 'once':
      return t('cron.schedule.summary.once', { date: schedule.date ?? '', time: schedule.time ?? '' });
    default:
      return '';
  }
}
