import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { transform } from 'esbuild';

// Execute the actual label hook without mounting unrelated member/task UI.
const source = readFileSync(new URL('../src/components/teamArea/TeamMembersPanel.tsx', import.meta.url), 'utf8');
const start = source.indexOf('function useTeamQuotaLabel(');
const end = source.indexOf('\nfunction ', start + 1);
assert.ok(start >= 0 && end > start, 'the quota hook must be present');
const { code } = await transform(source.slice(start, end), { loader: 'tsx', format: 'cjs' });

for (const limit of [5, 2147483647]) {
  test(`member quota label only shows user usage for limit ${limit}`, async () => {
    let label;
    let request;
    const translations = [];
    const context = vm.createContext({
      TEAM_QUOTA_INT32_MAX: 2147483647,
      useState: () => ['', value => { label = value; }],
      useEffect: effect => { effect(); },
      useTranslation: () => ({ t: (key, values) => {
        translations.push(key);
        return key === 'team.unlimited' ? 'unlimited' : `Teams ${values.used}/${values.limit}`;
      } }),
      webRequest: (method, params) => {
        request = { method, params };
        return Promise.resolve({
          teams: { used: 2, limit },
          org: { used: 100, limit: 2147483647 },
        });
      },
    });
    vm.runInContext(`${code}\nuseTeamQuotaLabel();`, context);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(request.method, 'team.quota.get');
    assert.equal(label, `Teams 2/${limit === 2147483647 ? 'unlimited' : '5'}`);
    assert.equal(translations.includes('team.orgQuotaUsage'), false);
  });
}
