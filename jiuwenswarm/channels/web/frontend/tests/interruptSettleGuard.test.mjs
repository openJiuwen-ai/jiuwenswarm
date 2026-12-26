import assert from 'node:assert/strict';
import test from 'node:test';

import {
  shouldReportWorkerInterruption,
} from '../node_modules/.cache/interrupt-settle/interruptSettleGuard.mjs';

test('worker-instance recovery only reports interruption while work is active', () => {
  assert.equal(shouldReportWorkerInterruption(true, false, false), false);
  assert.equal(shouldReportWorkerInterruption(true, true, false), true);
  assert.equal(shouldReportWorkerInterruption(true, false, true), true);
  assert.equal(shouldReportWorkerInterruption(false, true, true), false);
});
