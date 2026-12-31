import assert from 'node:assert/strict';
import test from 'node:test';

import {
  avatarForState,
  memberAvatarProfile,
  resolveTeamMemberAvatar,
} from '../node_modules/.cache/team-member-avatar/teamMemberAvatar.js';

test('leader and user keep their dedicated avatars', () => {
  assert.equal(resolveTeamMemberAvatar('team_leader').kind, 'leader');
  assert.equal(resolveTeamMemberAvatar('user').kind, 'user');
});

test('an ordinary teammate falls back to the hashed illustration set', () => {
  const avatar = resolveTeamMemberAvatar('researcher-1', { role: 'teammate' });
  assert.equal(avatar.kind, 'member');
  assert.ok(avatar.backgroundColor);
});

test('a human member gets the human avatar set', () => {
  const byRole = resolveTeamMemberAvatar('reviewer-1', { role: 'human_agent' });
  // 老事件只带 mode='human'，两种表达等价
  const byMode = resolveTeamMemberAvatar('reviewer-1', { mode: 'human' });

  assert.equal(byRole.kind, 'human');
  assert.equal(byMode.kind, 'human');
  assert.equal(byRole.src, byMode.src);
  assert.notEqual(byRole.src, resolveTeamMemberAvatar('reviewer-1', { role: 'teammate' }).src);
});

test('claude and codex CLI members get distinct brand avatars', () => {
  const claude = resolveTeamMemberAvatar('cli-1', { role: 'teammate', cliAgent: 'claude' });
  const codex = resolveTeamMemberAvatar('cli-2', { role: 'teammate', cliAgent: 'codex' });

  assert.equal(claude.kind, 'cli');
  assert.equal(codex.kind, 'cli');
  assert.notEqual(claude.src, codex.src);
  // 品牌图标统一中性底，不走成员那套彩色底
  assert.equal(claude.backgroundColor, codex.backgroundColor);
});

test('CLI backend names are normalized before matching', () => {
  const claude = resolveTeamMemberAvatar('cli-1', { cliAgent: 'claude' });
  assert.equal(resolveTeamMemberAvatar('cli-1', { cliAgent: 'Claude-Code' }).src, claude.src);
  assert.equal(resolveTeamMemberAvatar('cli-1', { cliAgent: '  CLAUDE  ' }).src, claude.src);

  // 未知后端不冒充品牌头像，退回普通成员那套
  assert.equal(resolveTeamMemberAvatar('cli-9', { cliAgent: 'hermes' }).kind, 'member');
  assert.equal(resolveTeamMemberAvatar('cli-9', { cliAgent: '' }).kind, 'member');
});

test('CLI experts keep their brand avatar and gain the existing expert badge', () => {
  for (const cliAgent of ['claude', 'codex']) {
    const plain = resolveTeamMemberAvatar('ux-expert', { cliAgent });
    for (const expertIdentity of [{ agentTemplate: 'design/ux-expert' }, { packageMember: true }]) {
      const expert = resolveTeamMemberAvatar('ux-expert', { cliAgent, ...expertIdentity });
      assert.equal(expert.kind, 'cli');
      assert.equal(expert.src, plain.src);
      assert.equal(expert.backgroundColor, plain.backgroundColor);
      assert.equal(expert.badge, 'expert');
    }
    assert.equal(plain.badge, undefined);
  }
});

test('an expert with an unknown harness still gets the expert badge', () => {
  const expert = resolveTeamMemberAvatar('ux-expert', { cliAgent: 'custom-harness', agentTemplate: 'ux-expert' });
  assert.equal(expert.kind, 'expert');
  assert.equal(expert.badge, 'expert');
});

test('CLI identity wins over human identity', () => {
  // 一个成员不可能既是真人又是 CLI，但真出现脏数据时优先认 CLI，避免拿人类头像
  // 去代表一个进程。
  const avatar = resolveTeamMemberAvatar('cli-1', { role: 'human_agent', cliAgent: 'codex' });
  assert.equal(avatar.kind, 'cli');
});

test('an expert renders the hashed illustration with the badge even when the package has an image', () => {
  const withImage = resolveTeamMemberAvatar('视频镜头师', { agentTemplate: 'clip', avatar: 'data:image/svg+xml;base64,QUJD' });
  const withoutImage = resolveTeamMemberAvatar('视频镜头师', { agentTemplate: 'clip' });
  assert.equal(withImage.kind, 'expert');
  assert.equal(withImage.src, withoutImage.src);
  assert.equal(withImage.badge, 'expert');
});

test('an expert without a package avatar gets the hashed illustration plus the expert badge', () => {
  const expert = resolveTeamMemberAvatar('视频镜头师', { agentTemplate: 'clip' });
  const plain = resolveTeamMemberAvatar('视频镜头师', {});
  assert.equal(expert.kind, 'expert');
  assert.equal(expert.badge, 'expert');
  assert.equal(expert.src, plain.src);
  assert.equal(expert.backgroundColor, plain.backgroundColor);
  assert.equal(plain.kind, 'member');
  assert.equal(plain.badge, undefined);
});

test('a package member without an avatar gets the same illustration-plus-badge look (in and out of swarmflow)', () => {
  const avatar = resolveTeamMemberAvatar('行程体验设计师', { packageMember: true });
  assert.equal(avatar.kind, 'expert');
  assert.equal(avatar.badge, 'expert');
  assert.equal(avatar.letter, undefined);
});

test('a package member ignores the package image too — same illustration-plus-badge look', () => {
  const withImage = resolveTeamMemberAvatar('storyboard', { packageMember: true, avatar: 'https://example.com/a.png' });
  const withoutImage = resolveTeamMemberAvatar('storyboard', { packageMember: true });
  assert.equal(withImage.kind, 'expert');
  assert.equal(withImage.src, withoutImage.src);
  assert.equal(withImage.badge, 'expert');
});

test('IDs from team messages and the group user match only their own profile', () => {
  const profiles = ['team-leader', 'team_leader', 'user'].map((memberId) => ({
    memberId,
    default: memberId,
    running: memberId + '.webp',
  }));
  const pool = [{ default: 'research' }, { default: 'design' }];
  const all = [...pool, ...profiles];
  for (const profile of profiles) {
    const selected = memberAvatarProfile(all, profile.memberId, resolveTeamMemberAvatar(profile.memberId).kind);
    assert.equal(avatarForState(selected, 'running'), profile.running);
    assert.equal(avatarForState(selected, 'done'), profile.default);
  }
  for (const id of ['industry-researcher', 'practice-researcher', 'User']) {
    const profile = memberAvatarProfile(all, id, 'member');
    assert.ok(pool.includes(profile));
    assert.equal(memberAvatarProfile([...profiles, ...pool], id, 'member'), profile);
    assert.equal(memberAvatarProfile(profiles, id, 'member'), undefined);
  }
  assert.equal(memberAvatarProfile(pool, 'user', 'user'), undefined);
  assert.equal(memberAvatarProfile(pool, 'team-leader', 'leader'), undefined);
  assert.equal(memberAvatarProfile(null, 'worker', 'member'), undefined);
});

test('leader role loses to exact identities and never enters the pool', () => {
  const role = { role: 'leader', default: 'leader' };
  const named = { memberId: 'director', default: 'named' };
  const pool = { default: 'team' };
  assert.equal(memberAvatarProfile([role, named, pool], 'director', 'leader'), named);
  assert.equal(memberAvatarProfile([role, named, pool], 'custom', 'leader'), role);
  assert.equal(memberAvatarProfile([role, named, pool], 'worker', 'member'), pool);
  assert.equal(memberAvatarProfile([role, named], 'worker', 'member'), undefined);
  for (const kind of ['cli', 'user', 'expert', 'human'])
    assert.equal(memberAvatarProfile([pool], 'other', kind), undefined);
});
