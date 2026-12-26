import assert from 'node:assert/strict';
import test from 'node:test';

import {
  cronExprToSchedule,
  scheduleToCronExpr,
} from '../node_modules/.cache/cron-schedule-convert/scheduleConvert.mjs';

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
