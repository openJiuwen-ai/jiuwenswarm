import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  cronExprToSchedule,
  summarizeSchedule,
  scheduleToCronExpr,
} from '../node_modules/.cache/cron-schedule-convert/scheduleConvert.mjs';

const localeDir = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  'src',
  'i18n',
  'locales',
);

function makeT(catalog) {
  return (key, options) => {
    let text = key.split('.').reduce((node, part) => (node == null ? undefined : node[part]), catalog);
    if (typeof text !== 'string') return key;
    for (const [name, value] of Object.entries(options ?? {})) {
      text = text.replaceAll(`{{${name}}}`, String(value));
    }
    return text;
  };
}

const zhCatalog = JSON.parse(readFileSync(path.join(localeDir, 'zh.json'), 'utf8'));
const enCatalog = JSON.parse(readFileSync(path.join(localeDir, 'en.json'), 'utf8'));

test('cronExprToSchedule parses the fifth-week monthly weekday expression', () => {
  assert.deepEqual(cronExprToSchedule('0 0 9 ? * 1#5 *'), {
    kind: 'monthlyWeekday',
    time: '09:00',
    weekdays: [1],
    weekOfMonth: 5,
  });
});

test('summarizeSchedule renders week 5 without leaking raw i18n keys', () => {
  const schedule = cronExprToSchedule('0 0 9 ? * 1#5 *');
  assert.equal(summarizeSchedule(schedule, makeT(zhCatalog)), '每月第五周 周一 09:00');
  assert.equal(summarizeSchedule(schedule, makeT(enCatalog)), 'Monthly, week 5, Mon at 09:00');
});

test('recognizes month alpha aliases when parsing yearly and once expressions', () => {
  assert.deepEqual(cronExprToSchedule('0 0 9 1 JAN ? *'), {
    kind: 'yearly',
    time: '09:00',
    day: 1,
    month: 1,
  });
  assert.deepEqual(cronExprToSchedule('0 0 9 1 jan ? *'), {
    kind: 'yearly',
    time: '09:00',
    day: 1,
    month: 1,
  });
  assert.deepEqual(cronExprToSchedule('0 0 9 15 DEC ? *'), {
    kind: 'yearly',
    time: '09:00',
    day: 15,
    month: 12,
  });
  assert.deepEqual(cronExprToSchedule('0 0 9 1 JAN ? 2027'), {
    kind: 'once',
    time: '09:00',
    date: '2027-01-01',
  });
});

test('does not normalize non-month strings', () => {
  assert.equal(cronExprToSchedule('0 0 9 1 JANUARY ? *'), null);
});

test('interval minutes reject below min and accept the min boundary', () => {
  assert.equal(
    scheduleToCronExpr({ kind: 'interval', intervalUnit: 'minutes', everyMinutes: 3 }),
    '',
  );
  assert.equal(
    scheduleToCronExpr({ kind: 'interval', intervalUnit: 'minutes', everyMinutes: 4 }),
    '',
  );
  assert.equal(
    scheduleToCronExpr({ kind: 'interval', intervalUnit: 'minutes', everyMinutes: 5 }),
    '0 */5 * * * * *',
  );
  assert.equal(
    scheduleToCronExpr({ kind: 'interval', intervalUnit: 'hours', everyHours: 0 }),
    '',
  );
  assert.equal(
    scheduleToCronExpr({ kind: 'interval', intervalUnit: 'hours', everyHours: 1 }),
    '0 0 */1 * * * *',
  );
});

test('cronExprToSchedule rejects sub-min minute intervals so expression tab keeps the original', () => {
  assert.equal(cronExprToSchedule('0 */3 * * * * *'), null);
  assert.equal(cronExprToSchedule('0 */4 * * * * *'), null);
  assert.deepEqual(cronExprToSchedule('0 */5 * * * * *'), {
    kind: 'interval',
    intervalUnit: 'minutes',
    everyMinutes: 5,
  });
});
