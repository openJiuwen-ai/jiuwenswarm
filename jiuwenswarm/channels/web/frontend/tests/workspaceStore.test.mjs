import assert from 'node:assert/strict';
import test, { beforeEach } from 'node:test';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';

const vite = await createServer({
  configFile: false,
  cacheDir: 'node_modules/.cache/workspace-store/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});
let modules;
try {
  modules = await Promise.all([
    vite.ssrLoadModule('/src/stores/workspaceStore.ts'),
    vite.ssrLoadModule('/src/features/workspace/projectRegistryClient.ts'),
    vite.ssrLoadModule('/src/stores/cronStore.ts'),
    vite.ssrLoadModule('/src/stores/sessionStore.ts'),
    vite.ssrLoadModule('/src/stores/chatStore.ts'),
    vite.ssrLoadModule('/src/services/webClient.ts'),
    vite.ssrLoadModule('/src/features/webuiExtensionsV2/releaseNativeWorkspace.ts'),
    vite.ssrLoadModule('/src/services/nativeWorkspaceStorage.ts'),
    vite.ssrLoadModule('/src/stores/goalStore.ts'),
    vite.ssrLoadModule('/src/features/sessionAssets/attachmentDraftRegistry.ts'),
    vite.ssrLoadModule('/src/features/designer/designerChatHistory.ts'),
    vite.ssrLoadModule('/src/features/teamConnectionPresentation.ts'),
  ]);
} finally {
  await vite.close();
}
const [
  { useWorkspaceStore }, { projectRegistryClient }, { useCronStore }, { useSessionStore },
  { useChatStore, conversationKey }, { nativeConnections }, { activateNativeWorkspace, releaseNativeWorkspace },
  { getWorkspaceContext, setWorkspaceContext }, { useGoalStore }, { attachmentDraftsBySession },
  { readPersistedDesignerChat, persistDesignerChat }, { loadTeamConnectionPresentation, saveTeamConnectionPresentation },
] = modules;
const initialState = useWorkspaceStore.getState();
const initialSessionState = useSessionStore.getState();
const initialCronState = useCronStore.getState();
const project = {
  project_id: 'new-project',
  name: 'New project',
  project_dir: '/workspace/new-project',
  work_mode: 'code',
};

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

beforeEach((t) => {
  useWorkspaceStore.setState({ ...initialState, workMode: 'code' }, true);
  useSessionStore.setState(initialSessionState, true);
  useCronStore.setState(initialCronState, true);
  t.mock.method(projectRegistryClient, 'pinnedSessions', async () => ({ sessions: [] }));
  t.mock.method(useCronStore.getState(), 'loadJobs', async () => {});
});

test('blank projects belong to the current service and selected directories belong to the workstation', async (t) => {
  const local = 'local', cloud = 'work';
  const snapshot = { defaultConnection: local, visible: [local, cloud],
    services: [{ id: local, transport: 'local' }, { id: cloud, transport: 'ws' }] };
  t.mock.method(nativeConnections, 'getSnapshot', () => snapshot);
  const calls = [];
  t.mock.method(nativeConnections, 'request', async (method, params, _options, scope) => {
    const row = { ...project, project_id: scope === 'local' ? '42' : `${scope}:42` };
    if (method === 'project.list') return { projects: [row] };
    assert.equal(method, 'project.create');
    calls.push([scope, params.project_dir]);
    return row;
  });
  const previous = useChatStore.getState().activeSessionId;
  try {
    useChatStore.getState().setActiveSessionId(`${cloud}:new`);
    const cloudProject = await useWorkspaceStore.getState().createProject('cloud project', '');
    assert.equal(cloudProject.project_id, `${cloud}:42`);
    useWorkspaceStore.getState().setSelectedProject(cloudProject);
    const localProject = await useWorkspaceStore.getState().createProject('existing local directory', '/local/folder');
    assert.equal(localProject.project_id, '42');
    assert.equal(useWorkspaceStore.getState().selectedProject.project_id, cloudProject.project_id);
    useChatStore.getState().setActiveSessionId('new');
    await useWorkspaceStore.getState().createProject('local project', '');
    assert.deepEqual(calls, [[cloud, ''], [local, '/local/folder'], [local, '']]);
  } finally {
    useChatStore.setState({ activeSessionId: previous });
  }
});

test('opening a local conversation only updates its own project when the cloud default comes first', () => {
  const cloud = { ...project, project_id: 'cloud:default', is_default: true, work_mode: 'work' };
  const local = { ...cloud, project_id: 'default' };
  const session = { session_id: 'same-id', project_id: local.project_id, title: 'Local history', work_mode: 'work' };
  const remoteSession = { ...session, session_id: 'cloud:same-id', project_id: cloud.project_id, title: 'Cloud history' };
  useWorkspaceStore.setState({
    workMode: 'work',
    projects: [cloud, local],
    projectSessions: { [cloud.project_id]: [remoteSession], [local.project_id]: [session] },
  });

  useWorkspaceStore.getState().upsertSession({ ...session, title: 'Opened history' });
  useWorkspaceStore.getState().upsertSession({ ...session, title: 'Opened history again' });
  assert.deepEqual(useWorkspaceStore.getState().projectSessions, {
    [cloud.project_id]: [remoteSession],
    [local.project_id]: [{ ...session, title: 'Opened history again' }],
  });
});

test('default session requests share the task list limit and reset together on a mode switch', async (t) => {
  const makeDefault = (workMode, serviceId) => {
    const id = workMode === 'code' ? 'default_code' : 'default';
    return {
      ...project, work_mode: workMode, is_default: true,
      project_id: serviceId === 'local' ? id : `${serviceId}:${id}`,
    };
  };
  const snapshot = { visible: ['cloud', 'local'] };
  t.mock.method(nativeConnections, 'getSnapshot', () => snapshot);
  t.mock.method(projectRegistryClient, 'list', async (_filter, mode, service) => ({
    projects: [makeDefault(mode, service)],
  }));
  t.mock.method(projectRegistryClient, 'pinnedSessions', async () => ({ sessions: [] }));
  const requests = t.mock.method(projectRegistryClient, 'getSessions', async () => ({ sessions: [], total: 0 }));
  const store = useWorkspaceStore.getState();
  await store.setWorkMode('work');
  await store.setConversationLimit(20);
  assert.equal(useWorkspaceStore.getState().conversationLimit, 20);
  await store.setWorkMode('code');
  await store.refreshWorkspaceData();
  assert.equal(useWorkspaceStore.getState().conversationLimit, 10);
  assert.deepEqual(requests.mock.calls.map(({ arguments: args }) => args), [
    ['cloud:default', 20, 'work'], ['default', 20, 'work'],
    ['cloud:default_code', 10, 'code'], ['default_code', 10, 'code'],
  ]);

  store.upsertSession({ session_id: 'late-work-session', project_id: 'default', work_mode: 'work' });
  assert.equal(useWorkspaceStore.getState().projectSessions.default, undefined);
});

test('single-service pagination uses its project limit and keeps the standalone activity order', async (t) => {
  const local = { ...project, project_id: 'default', is_default: true, work_mode: 'work' };
  const current = { session_id: 'recent', last_user_message_at: 10, project_id: 'default', work_mode: 'work' };
  const legacy = { ...current, session_id: 'legacy', last_user_message_at: null, last_message_at: 20 };
  t.mock.method(nativeConnections, 'getSnapshot', () => ({ visible: ['local'] }));
  const reads = t.mock.method(projectRegistryClient, 'getSessions', async () => ({ sessions: [current, legacy], total: 2 }));
  useWorkspaceStore.setState({ workMode: 'work', projects: [local], conversationLimit: 40 });
  const state = useWorkspaceStore.getState();
  await state.loadProjectSessions('default');
  await state.showMoreSessions('default');
  await state.collapseSessions('default');
  assert.deepEqual(reads.mock.calls.map(({ arguments: args }) => args), [
    ['default', 10, 'work'], ['default', 20, 'work'], ['default', 10, 'work'],
  ]);
  state.upsertSession(legacy);
  assert.deepEqual(useWorkspaceStore.getState().projectSessions.default, [legacy, current]);
});

test('a late pre-creation list cannot remove the newly created project from the catalogue', async (t) => {
  const oldList = deferred();
  let calls = 0;
  t.mock.method(projectRegistryClient, 'list', () => (
    calls++ === 0 ? oldList.promise : Promise.resolve({ projects: [project] })
  ));
  t.mock.method(projectRegistryClient, 'create', async () => ({ project_id: project.project_id }));

  const pending = useWorkspaceStore.getState().loadProjects();
  const created = await useWorkspaceStore.getState().createProject(project.name, project.project_dir);
  assert.equal(created.project_id, project.project_id);
  assert.equal(useWorkspaceStore.getState().expandedProjectIds[project.project_id], true);

  oldList.resolve({ projects: [] });
  await pending;
  assert.deepEqual(useWorkspaceStore.getState().projects.map((item) => item.project_id), [project.project_id]);
  assert.equal(useWorkspaceStore.getState().expandedProjectIds[project.project_id], true);
});

test('an older list failure cannot overwrite a newer successful refresh', async (t) => {
  const oldList = deferred();
  let calls = 0;
  t.mock.method(projectRegistryClient, 'list', () => (
    calls++ === 0 ? oldList.promise : Promise.resolve({ projects: [project] })
  ));
  const pending = useWorkspaceStore.getState().loadProjects();
  await useWorkspaceStore.getState().loadProjects();
  oldList.reject(new Error('old request failed'));
  await pending;
  assert.equal(useWorkspaceStore.getState().error, null);
  assert.equal(useWorkspaceStore.getState().isLoadingProjects, false);
  assert.equal(useWorkspaceStore.getState().projects[0]?.project_id, project.project_id);
});

for (const outcome of ['success', 'failure']) {
  test(`an older ${outcome} does not end loading while a newer list is pending`, async (t) => {
    const oldList = deferred();
    const newList = deferred();
    let calls = 0;
    t.mock.method(projectRegistryClient, 'list', () => (++calls === 1 ? oldList.promise : newList.promise));
    const first = useWorkspaceStore.getState().loadProjects();
    const second = useWorkspaceStore.getState().loadProjects();
    if (outcome === 'success') oldList.resolve({ projects: [] });
    else oldList.reject(new Error('old request failed'));
    await first;
    assert.equal(useWorkspaceStore.getState().isLoadingProjects, true);
    assert.equal(useWorkspaceStore.getState().error, null);
    newList.resolve({ projects: [project] });
    assert.equal(await second, true);
    assert.equal(useWorkspaceStore.getState().isLoadingProjects, false);
  });
}

test('the current request still reports failure and ends loading', async (t) => {
  t.mock.method(projectRegistryClient, 'list', async () => { throw new Error('current request failed'); });
  assert.equal(await useWorkspaceStore.getState().loadProjects(), false);
  assert.equal(useWorkspaceStore.getState().error, 'current request failed');
  assert.equal(useWorkspaceStore.getState().isLoadingProjects, false);
});

for (const removesCurrent of [true, false]) {
  test(`removing sessions ${removesCurrent ? 'leaves an archived' : 'keeps an unrelated'} chat route`, (t) => {
    const removed = { session_id: 'archived-session', project_id: project.project_id };
    const kept = { session_id: 'kept-session', project_id: project.project_id };
    const current = removesCurrent ? removed : kept;
    const navigations = [];
    const events = [];
    const previousWindow = globalThis.window;
    const previousPopStateEvent = globalThis.PopStateEvent;
    globalThis.window = {
      location: { pathname: `/chat/${current.session_id}` },
      history: { replaceState: (_state, _title, path) => navigations.push(path) },
      dispatchEvent: (event) => events.push(event.type),
    };
    globalThis.PopStateEvent = class extends Event {};
    t.after(() => {
      if (previousWindow === undefined) delete globalThis.window;
      else globalThis.window = previousWindow;
      if (previousPopStateEvent === undefined) delete globalThis.PopStateEvent;
      else globalThis.PopStateEvent = previousPopStateEvent;
    });
    useWorkspaceStore.setState({
      projects: [project],
      projectSessions: { [project.project_id]: [removed, kept] },
      pinnedSessions: [removed],
    });
    useSessionStore.setState({ sessions: [removed, kept], currentSession: current });

    useWorkspaceStore.getState().removeSessions([removed.session_id]);

    assert.deepEqual(navigations, removesCurrent ? ['/chat/new'] : []);
    assert.deepEqual(events, removesCurrent ? ['popstate'] : []);
    assert.deepEqual(useWorkspaceStore.getState().projectSessions[project.project_id], [kept]);
    assert.deepEqual(useWorkspaceStore.getState().pinnedSessions, []);
    assert.deepEqual(useSessionStore.getState().sessions, [kept]);
    assert.equal(useSessionStore.getState().currentSession, removesCurrent ? null : kept);
  });
}

test('an authoritative list still clears selection for a removed project', async (t) => {
  useWorkspaceStore.setState({ projects: [project], selectedProject: project });
  t.mock.method(projectRegistryClient, 'list', async () => ({ projects: [] }));
  await useWorkspaceStore.getState().loadProjects();
  assert.deepEqual(useWorkspaceStore.getState().projects, []);
  assert.equal(useWorkspaceStore.getState().selectedProject, null);
});

for (const slowResource of ['projects', 'cron']) {
  test(`project removal completes while ${slowResource} reconciliation is pending`, async (t) => {
    const refresh = deferred();
    const result = { project_id: project.project_id, hidden: true, affected_sessions: 0 };
    t.mock.method(projectRegistryClient, 'remove', async () => result);
    t.mock.method(projectRegistryClient, 'list', () => (
      slowResource === 'projects' ? refresh.promise : Promise.resolve({ projects: [] })
    ));
    const cronMock = t.mock.method(useCronStore.getState(), 'loadJobs', () => (
      slowResource === 'cron' ? refresh.promise : Promise.resolve(true)
    ));
    const previousWindow = globalThis.window;
    globalThis.window = { location: { pathname: '/chat/new' } };
    t.after(() => {
      if (previousWindow === undefined) delete globalThis.window;
      else globalThis.window = previousWindow;
    });
    useWorkspaceStore.setState({ projects: [project], selectedProject: project });
    let resolved = false;
    const removal = useWorkspaceStore.getState().removeProject(project.project_id).then((value) => {
      resolved = true;
      return value;
    });
    try {
      await new Promise((resolve) => setImmediate(resolve));
      assert.equal(resolved, true, 'successful removal must not wait for list requests');
      assert.deepEqual(useWorkspaceStore.getState().projects, []);
      assert.equal(useWorkspaceStore.getState().selectedProject, null);
      assert.deepEqual(await removal, result);
    } finally {
      refresh.resolve(slowResource === 'projects' ? { projects: [] } : true);
      await removal;
      await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(cronMock.mock.callCount(), 1, 'removal refreshes cron jobs only once');
  });
}

test('a failed project removal keeps the local project and does not reconcile lists', async (t) => {
  const error = new Error('removal rejected');
  t.mock.method(projectRegistryClient, 'remove', async () => { throw error; });
  const refresh = t.mock.method(useWorkspaceStore.getState(), 'refreshWorkspaceAndCron', async () => {});
  useWorkspaceStore.setState({ projects: [project], selectedProject: project });
  await assert.rejects(useWorkspaceStore.getState().removeProject(project.project_id), error);
  assert.deepEqual(useWorkspaceStore.getState().projects, [project]);
  assert.equal(useWorkspaceStore.getState().selectedProject, project);
  assert.equal(refresh.mock.callCount(), 0);
});

test('a failed background refresh does not reject a completed project removal', async (t) => {
  const result = { project_id: project.project_id, hidden: true };
  t.mock.method(projectRegistryClient, 'remove', async () => result);
  t.mock.method(useWorkspaceStore.getState(), 'refreshWorkspaceAndCron', async () => {
    throw new Error('refresh failed');
  });
  const warning = t.mock.method(console, 'warn', () => {});
  const previousWindow = globalThis.window;
  globalThis.window = { location: { pathname: '/chat/new' } };
  t.after(() => {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  });
  useWorkspaceStore.setState({ projects: [project] });
  assert.deepEqual(await useWorkspaceStore.getState().removeProject(project.project_id), result);
  assert.deepEqual(useWorkspaceStore.getState().projects, []);
  assert.equal(warning.mock.callCount(), 1);
});

test('switching away and back invalidates the first request for the same mode', async (t) => {
  const lists = [deferred(), deferred(), deferred()];
  let calls = 0;
  const listMock = t.mock.method(projectRegistryClient, 'list', () => lists[calls++].promise);
  const originalCode = useWorkspaceStore.getState().loadProjects();
  const work = useWorkspaceStore.getState().setWorkMode('work');
  const code = useWorkspaceStore.getState().setWorkMode('code');
  lists[0].resolve({ projects: [project] });
  lists[1].resolve({ projects: [] });
  await Promise.all([originalCode, work]);
  assert.deepEqual(useWorkspaceStore.getState().projects, []);
  assert.equal(useWorkspaceStore.getState().isLoadingProjects, true);
  lists[2].resolve({ projects: [project] });
  await code;
  assert.deepEqual(listMock.mock.calls.map((call) => call.arguments[1]), ['code', 'work', 'code']);
  assert.equal(useWorkspaceStore.getState().projects[0]?.project_id, project.project_id);
});

test('createProject can finish its refresh while a later list request is still pending', async (t) => {
  const createdList = deferred();
  const laterList = deferred();
  const refreshStarted = deferred();
  let calls = 0;
  t.mock.method(projectRegistryClient, 'create', async () => ({ project_id: project.project_id }));
  t.mock.method(projectRegistryClient, 'list', () => {
    if (++calls === 1) {
      refreshStarted.resolve();
      return createdList.promise;
    }
    return laterList.promise;
  });
  const creation = useWorkspaceStore.getState().createProject(project.name, project.project_dir);
  await refreshStarted.promise;
  const later = useWorkspaceStore.getState().loadProjects();
  createdList.resolve({ projects: [project] });
  const created = await creation;
  assert.equal(created.project_id, project.project_id);
  assert.equal(useWorkspaceStore.getState().expandedProjectIds[project.project_id], true);
  assert.equal(useWorkspaceStore.getState().isLoadingProjects, true);
  laterList.resolve({ projects: [project] });
  await later;
  assert.equal(useWorkspaceStore.getState().expandedProjectIds[project.project_id], true);
  assert.equal(useWorkspaceStore.getState().isLoadingProjects, false);
});

function sessionRows(count, prefix = 'session') {
  return Array.from({ length: count }, (_, index) => ({
    session_id: `${prefix}-${index}`, title: `${prefix}-${index}`, work_mode: 'code',
    project_id: project.project_id, created_at: '', updated_at: '', last_user_message_at: 1,
  }));
}

for (const outcome of ['success', 'failure']) {
  test(`a late project session ${outcome} cannot undo load more`, async (t) => {
    const older = deferred();
    let calls = 0;
    t.mock.method(projectRegistryClient, 'getSessions', () => (++calls === 1
      ? older.promise : Promise.resolve({ sessions: sessionRows(20), total: 20 })));
    useWorkspaceStore.setState({
      projects: [project], projectSessions: { [project.project_id]: sessionRows(10) },
      sessionVisibility: { [project.project_id]: { visibleCount: 10 } },
    });
    const refresh = useWorkspaceStore.getState().loadProjectSessions(project.project_id, 10);
    await useWorkspaceStore.getState().showMoreSessions(project.project_id);
    if (outcome === 'success') older.resolve({ sessions: sessionRows(10), total: 20 });
    else older.reject(new Error('older session query failed'));
    await refresh;
    const state = useWorkspaceStore.getState();
    assert.equal(state.projectSessions[project.project_id].length, 20);
    assert.equal(state.sessionVisibility[project.project_id].visibleCount, 20);
    assert.equal(state.projectSessionTotals[project.project_id], 20);
    assert.equal(state.error, null);
  });

  test(`a late pinned session ${outcome} cannot replace a newer list`, async (t) => {
    const older = deferred();
    let calls = 0;
    const pinned = { ...sessionRows(1, 'new-pin')[0], pinned: true };
    t.mock.method(projectRegistryClient, 'pinnedSessions', () => (++calls === 1
      ? older.promise : Promise.resolve({ sessions: [pinned] })));
    const first = useWorkspaceStore.getState().loadPinnedSessions();
    await useWorkspaceStore.getState().loadPinnedSessions();
    if (outcome === 'success') older.resolve({ sessions: [] });
    else older.reject(new Error('older pinned query failed'));
    await first;
    assert.deepEqual(useWorkspaceStore.getState().pinnedSessions.map(row => row.session_id), [pinned.session_id]);
    assert.equal(useWorkspaceStore.getState().error, null);
  });

  test(`an older cron ${outcome} cannot finish a newer loading indicator`, async (t) => {
    const older = deferred();
    const newer = deferred();
    let calls = 0;
    t.mock.method(projectRegistryClient, 'getCronSessions', () => (++calls === 1 ? older.promise : newer.promise));
    const first = useCronStore.getState().loadCronSessions(project.project_id, 'job');
    const second = useCronStore.getState().loadCronSessions(project.project_id, 'job');
    if (outcome === 'success') older.resolve({ sessions: sessionRows(1, 'old-run') });
    else older.reject(new Error('older cron query failed'));
    await first;
    const stillLoading = useCronStore.getState().cronSessionsLoading.job;
    newer.resolve({ sessions: sessionRows(2, 'new-run') });
    await second;
    assert.equal(stillLoading, true);
    assert.equal(useCronStore.getState().cronSessions.job.length, 2);
    assert.equal(useCronStore.getState().cronSessionsLoading.job, false);
  });

  test(`a late cron ${outcome} cannot overwrite a completed newer query`, async (t) => {
    const older = deferred();
    let calls = 0;
    t.mock.method(projectRegistryClient, 'getCronSessions', () => (++calls === 1
      ? older.promise : Promise.resolve({ sessions: sessionRows(2, 'new-run') })));
    const first = useCronStore.getState().loadCronSessions(project.project_id, 'job');
    await useCronStore.getState().loadCronSessions(project.project_id, 'job');
    if (outcome === 'success') older.resolve({ sessions: sessionRows(1, 'old-run') });
    else older.reject(new Error('older cron query failed'));
    await first;
    assert.deepEqual(useCronStore.getState().cronSessions.job.map(row => row.session_id), ['new-run-0', 'new-run-1']);
    assert.equal(useCronStore.getState().cronSessionsLoading.job, false);
  });
}

test('project and cron session queries remain independent across resources', async (t) => {
  const projectA = deferred();
  const cronA = deferred();
  t.mock.method(projectRegistryClient, 'getSessions', (id) => id === 'a'
    ? projectA.promise : Promise.resolve({ sessions: sessionRows(1, 'b'), total: 1 }));
  t.mock.method(projectRegistryClient, 'getCronSessions', (_id, job) => job === 'a'
    ? cronA.promise : Promise.resolve({ sessions: sessionRows(1, 'b') }));
  const firstProject = useWorkspaceStore.getState().loadProjectSessions('a', 10);
  const firstCron = useCronStore.getState().loadCronSessions(project.project_id, 'a');
  await useWorkspaceStore.getState().loadProjectSessions('b', 10);
  await useCronStore.getState().loadCronSessions(project.project_id, 'b');
  projectA.resolve({ sessions: sessionRows(1, 'a'), total: 1 });
  cronA.resolve({ sessions: sessionRows(1, 'a') });
  await Promise.all([firstProject, firstCron]);
  assert.equal(useWorkspaceStore.getState().projectSessions.a[0].session_id, 'a-0');
  assert.equal(useWorkspaceStore.getState().projectSessions.b[0].session_id, 'b-0');
  assert.equal(useCronStore.getState().cronSessions.a[0].session_id, 'a-0');
  assert.equal(useCronStore.getState().cronSessions.b[0].session_id, 'b-0');
});

for (const target of ['project', 'pinned']) {
  test(`${target} results from before a work-mode round trip stay invalid`, async (t) => {
    const older = deferred();
    t.mock.method(projectRegistryClient, 'list', async () => ({ projects: [project] }));
    let first;
    if (target === 'project') {
      t.mock.method(projectRegistryClient, 'getSessions', () => older.promise);
      first = useWorkspaceStore.getState().loadProjectSessions(project.project_id, 10);
    } else {
      let calls = 0;
      t.mock.method(projectRegistryClient, 'pinnedSessions', () => (++calls === 1
        ? older.promise : Promise.resolve({ sessions: [] })));
      first = useWorkspaceStore.getState().loadPinnedSessions();
    }
    await useWorkspaceStore.getState().setWorkMode('work');
    await useWorkspaceStore.getState().setWorkMode('code');
    older.resolve({ sessions: sessionRows(1, 'old-mode'), total: 1 });
    await first;
    assert.deepEqual(useWorkspaceStore.getState().projectSessions, {});
    assert.deepEqual(useWorkspaceStore.getState().pinnedSessions, []);
  });
}

test('a current project or pinned failure remains visible and cron keeps its last list', async (t) => {
  t.mock.method(console, 'error', () => {});
  t.mock.method(projectRegistryClient, 'getSessions', async () => { throw new Error('current project failure'); });
  await useWorkspaceStore.getState().loadProjectSessions(project.project_id, 10);
  assert.equal(useWorkspaceStore.getState().error, 'current project failure');
  t.mock.method(projectRegistryClient, 'pinnedSessions', async () => { throw new Error('current pinned failure'); });
  await useWorkspaceStore.getState().loadPinnedSessions();
  assert.equal(useWorkspaceStore.getState().error, 'current pinned failure');
  useCronStore.setState({ cronSessions: { job: sessionRows(1, 'retained') } });
  t.mock.method(projectRegistryClient, 'getCronSessions', async () => { throw new Error('current cron failure'); });
  await useCronStore.getState().loadCronSessions(project.project_id, 'job');
  assert.equal(useCronStore.getState().cronSessions.job[0].session_id, 'retained-0');
  assert.equal(useCronStore.getState().cronSessionsLoading.job, false);
});

test('a workspace refresh retains a pending load-more limit', async (t) => {
  const older = deferred();
  let calls = 0;
  const limits = [];
  t.mock.method(projectRegistryClient, 'list', async () => ({ projects: [project] }));
  t.mock.method(projectRegistryClient, 'getSessions', (_id, limit) => {
    limits.push(limit);
    return ++calls === 1 ? older.promise : Promise.resolve({ sessions: sessionRows(limit), total: 30 });
  });
  useWorkspaceStore.setState({
    projects: [project],
    expandedProjectIds: { [project.project_id]: true },
    projectSessions: { [project.project_id]: sessionRows(10) },
  });
  const more = useWorkspaceStore.getState().showMoreSessions(project.project_id);
  await useWorkspaceStore.getState().refreshWorkspaceData();
  older.resolve({ sessions: sessionRows(20), total: 30 });
  await more;
  assert.deepEqual(limits, [20, 20]);
  assert.equal(useWorkspaceStore.getState().projectSessions[project.project_id].length, 20);
  assert.equal(useWorkspaceStore.getState().sessionVisibility[project.project_id].visibleCount, 20);
});

for (const target of ['project', 'pinned']) {
  test(`a new workspace refresh invalidates an older direct ${target} request`, async (t) => {
    const older = deferred();
    const list = deferred();
    t.mock.method(projectRegistryClient, 'list', () => list.promise);
    let first;
    if (target === 'project') {
      t.mock.method(projectRegistryClient, 'getSessions', () => older.promise);
      first = useWorkspaceStore.getState().loadProjectSessions(project.project_id, 10);
    } else {
      let calls = 0;
      t.mock.method(projectRegistryClient, 'pinnedSessions', () => ++calls === 1
        ? older.promise : Promise.resolve({ sessions: [] }));
      first = useWorkspaceStore.getState().loadPinnedSessions();
    }
    const refresh = useWorkspaceStore.getState().refreshWorkspaceData();
    older.resolve({ sessions: sessionRows(1, 'older-snapshot'), total: 1 });
    await first;
    const projectRows = { ...useWorkspaceStore.getState().projectSessions };
    const pins = [...useWorkspaceStore.getState().pinnedSessions];
    list.resolve({ projects: [] });
    await refresh;
    assert.deepEqual(projectRows, {});
    assert.deepEqual(pins, []);
  });
}

function nativeWorkspace(accountId, endpoint) {
  return {
    packageId: 'qa.native',
    accountId,
    services: [{ id: 'local', accountId }, { id: 'cloud', accountId, endpoint }],
  };
}

function workspaceBrowser(t) {
  const dom = new JSDOM('', { url: 'https://workspace.test/' });
  const previous = {};
  for (const key of ['window', 'localStorage', 'sessionStorage']) {
    previous[key] = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value: dom.window[key] });
  }
  const goal = useGoalStore.getState();
  const chat = useChatStore.getState();
  t.after(() => {
    setWorkspaceContext();
    useGoalStore.setState(goal, true);
    useChatStore.setState(chat, true);
    for (const key of Object.keys(previous)) {
      if (previous[key]) Object.defineProperty(globalThis, key, previous[key]);
      else delete globalThis[key];
    }
    dom.window.close();
  });
}

test('releasing an owner clears only its stored history and service records for the same raw IDs', (t) => {
  workspaceBrowser(t);
  const first = nativeWorkspace('a', 'wss://service.test:8130');
  const second = nativeWorkspace('b', 'wss://service.test:8130');
  const moved = nativeWorkspace('a', 'wss://service.test:8131');
  const sessionId = 'cloud:same-raw-id';

  function writeHistory(label) {
    useGoalStore.getState().recordCompletedGoalMessage({
      id: 'same-goal', sessionId, timestamp: '2026-11-29T08:00:00Z', content: label,
    });
    persistDesignerChat({ graph: [{ id: 'same-msg', kind: 'user', role: 'user', content: label, createdAt: 1 }] });
    saveTeamConnectionPresentation(sessionId, { memberIds: [label] });
  }

  function restoredHistory() {
    return [
      useGoalStore.getState().getCompletedGoalMessagesForSession(sessionId)[0]?.content,
      readPersistedDesignerChat().graph?.[0].content,
      loadTeamConnectionPresentation(sessionId)?.memberIds[0],
    ];
  }

  writeHistory('ordinary local');
  // These persistent records can coexist after independent tabs or browser refreshes.
  for (const [owner, label] of [[first, 'A'], [second, 'B'], [moved, 'A on a different port']]) {
    activateNativeWorkspace(owner, 'cloud');
    assert.deepEqual(restoredHistory(), [undefined, undefined, undefined]);
    writeHistory(label);
  }
  activateNativeWorkspace(first, 'cloud');
  assert.deepEqual(restoredHistory(), ['A', 'A', 'A']);
  releaseNativeWorkspace(first);
  assert.equal(getWorkspaceContext(), undefined);
  assert.deepEqual(restoredHistory(), Array(3).fill('ordinary local'));
  for (const [owner, label] of [[second, 'B'], [moved, 'A on a different port'], [first, undefined]]) {
    activateNativeWorkspace(owner, 'cloud');
    assert.deepEqual(restoredHistory(), Array(3).fill(label));
  }
});

test('logout drops the selected session, team history, text and attachment drafts before another account reuses the IDs', (t) => {
  workspaceBrowser(t);
  const first = nativeWorkspace('a', 'wss://service.test');
  const next = nativeWorkspace('b', 'wss://service.test');
  const owned = ['same', 'cloud:same', 'new', 'cloud:new', conversationKey('cloud:same', 'team-1')];
  const other = 'other:same';
  t.after(() => { for (const key of [...owned, other]) attachmentDraftsBySession.delete(key); });
  activateNativeWorkspace(first, 'cloud');
  const chat = useChatStore.getState();
  for (const key of [...owned, other]) {
    chat.ensureRuntime(key);
    chat.replaceHistoryMessages(key, [{ id: 'message', role: 'user', content: key, timestamp: 1 }]);
    chat.setInputValue(key, 'draft ' + key);
    attachmentDraftsBySession.set(key, [{ id: 'attachment ' + key }]);
    useGoalStore.getState().ensureRuntime(key);
    useSessionStore.getState().ensureRuntime(key);
  }
  chat.setActiveSessionId('cloud:same');
  const sessions = ['same', 'cloud:same', other].map((session_id) => ({ session_id }));
  useSessionStore.setState({ currentSession: sessions[1], sessions });
  releaseNativeWorkspace(first);
  activateNativeWorkspace(next, 'cloud');
  for (const key of owned) {
    assert.equal(chat.getRuntime(key), undefined, key);
    assert.equal(useGoalStore.getState().getRuntime(key), undefined, key);
    assert.equal(useSessionStore.getState().getRuntime(key), undefined, key);
    assert.equal(attachmentDraftsBySession.has(key), false, key);
  }
  assert.equal(useChatStore.getState().activeSessionId, null);
  assert.equal(useSessionStore.getState().currentSession, null);
  assert.deepEqual(useSessionStore.getState().sessions, [sessions[2]]);
  assert.equal(chat.getRuntime(other).messages[0].content, other);
  assert.equal(chat.getRuntime(other).inputValue, 'draft ' + other);
  assert.deepEqual(attachmentDraftsBySession.get(other), [{ id: 'attachment ' + other }]);
  assert.equal(chat.ensureRuntime('cloud:same').inputValue, '');
  assert.deepEqual(chat.getRuntime('cloud:same').messages, []);
});

for (const outcome of ['success', 'failure']) {
  test('late project, pinned and project-session ' + outcome + ' cannot repopulate the next account', async (t) => {
    workspaceBrowser(t);
    t.mock.method(console, 'error', () => {});
    const first = nativeWorkspace('a', 'wss://service.test');
    const next = nativeWorkspace('b', 'wss://service.test');
    const projectId = 'cloud:project';
    const reads = [deferred(), deferred(), deferred()];
    t.mock.method(projectRegistryClient, 'list', () => reads[0].promise);
    t.mock.method(projectRegistryClient, 'pinnedSessions', () => reads[1].promise);
    t.mock.method(projectRegistryClient, 'getSessions', () => reads[2].promise);
    activateNativeWorkspace(first, 'cloud');
    const store = useWorkspaceStore.getState();
    const pending = [store.loadProjects(), store.loadPinnedSessions(), store.loadProjectSessions(projectId, 10)];
    releaseNativeWorkspace(first);
    activateNativeWorkspace(next, 'cloud');
    const oldProject = { ...project, project_id: projectId, name: 'account A' };
    const oldSession = { ...sessionRows(1)[0], project_id: projectId, session_id: 'cloud:same', title: 'account A' };
    const responses = [{ projects: [oldProject] }, { sessions: [oldSession] }, { sessions: [oldSession], total: 1 }];
    for (const [index, read] of reads.entries()) {
      if (outcome === 'success') read.resolve(responses[index]);
      else read.reject(new Error('account A request failed'));
    }
    await Promise.all(pending);
    const after = useWorkspaceStore.getState();
    assert.deepEqual(after.projects, []);
    assert.deepEqual(after.pinnedSessions, []);
    assert.deepEqual(after.projectSessions, {});
    assert.deepEqual(after.projectSessionTotals, {});
    assert.deepEqual(after.sessionVisibility, {});
    assert.equal(after.isLoadingProjects, false);
    assert.equal(after.error, null);
  });
}
