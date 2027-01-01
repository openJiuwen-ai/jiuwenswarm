import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { build } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

await build({
  stdin: {
    contents: `export { TeamMemberAvatar } from './src/components/TeamMemberAvatar/index.tsx';
      export { workflowAgentIdentity } from './src/components/teamArea/workflowTypes.ts';
      export { getMemberAvatarIdentity } from './src/components/teamArea/shared.tsx';`,
    resolveDir: process.cwd(),
    loader: 'tsx',
  },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  outfile: 'node_modules/.cache/external-expert-avatar/avatar.mjs',
  define: { 'import.meta.env': '{}' },
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
});

const { TeamMemberAvatar, workflowAgentIdentity, getMemberAvatarIdentity } =
  await import('../node_modules/.cache/external-expert-avatar/avatar.mjs');

test('workflow and roster avatars show a star for CLI experts while retaining the CLI face', () => {
  for (const runtime of ['claude', 'codex', 'custom-harness']) {
    for (const template of ['ux-expert', 'design/ux-expert']) {
      const identities = [
        workflowAgentIdentity({ agent_type: runtime, agent_template: template }),
        getMemberAvatarIdentity({ member_id: 'wf:node', cli_agent: runtime, agent_template: template }),
      ];
      for (const identity of identities) {
        const markup = renderToStaticMarkup(createElement(TeamMemberAvatar, {
          member: 'ux-expert-A', conversationId: 'cli-expert-badge', identity,
        }));
        assert.match(markup, /data-testid="team-member-avatar-expert-badge"[^>]*>★<\/span>/);
        assert.match(markup, new RegExp(`data-avatar-kind="${runtime === 'custom-harness' ? 'expert' : 'cli'}"`));
      }
    }
    const markup = renderToStaticMarkup(createElement(TeamMemberAvatar, {
      member: 'plain-cli', conversationId: 'cli-expert-badge',
      identity: workflowAgentIdentity({ agent_type: runtime }),
    }));
    assert.doesNotMatch(markup, /team-member-avatar-expert-badge/);
  }
});
