import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { sessionCreationOptions } from "../dist/core/commands/builtins/session-options.js";
import { buildModeAutocompleteItems, createModeCommand, resolveModeTarget } from "../dist/core/commands/builtins/mode.js";
import { createNewCommand } from "../dist/core/commands/builtins/new.js";
import { createClearCommand } from "../dist/core/commands/builtins/clear.js";
import { createPersistCommand } from "../dist/core/commands/builtins/persist.js";
import { createWorkspaceCommand } from "../dist/core/commands/builtins/workspace-dir.js";
import { MemoryViewController } from "../dist/ui/memory-view.js";

function context(mode) {
  const calls = [], items = [], messages = [];
  let project = "/bound", session = "old";
  const ctx = { mode, sessionId: session, isProcessing: false,
    getCurrentProjectDir: () => project, getSessionProjectDir: () => project,
    setCurrentProjectDir: value => { project = value; }, validateDirPath: () => "valid",
    addTrustedDir: () => "added", getTrustedDirs: () => [project],
    sendEventOnly: (method, params) => calls.push({method, params}),
    setMode: value => { ctx.mode = value; }, updateSession: value => { session = value; },
    setSessionTitle: () => {}, clearEntries: () => {}, restoreHistory: async () => {},
    addItem: item => items.push(item), sendMessage: text => { messages.push(text); return "sent"; },
    request: async (method, params) => { calls.push({method, params}); return { session_id: "new", project_dir: params.project_dir, work_mode: "code" }; },
  };
  return { ctx, calls, items, messages, state: () => ({project, session}) };
}
for (const role of ["agent", "team"]) for (const env of ["work", "code"]) for (const phase of ["normal", "plan"]) {
  const mode = `${role}.${env}.${phase}`;
  test(`mode and creation preserve ${mode}`, async () => {
    const f = context(mode);
    for (const roleItem of buildModeAutocompleteItems().filter(item => ["agent", "team"].includes(item.label))) {
      assert.equal(resolveModeTarget(roleItem.value, mode), `${roleItem.label}.${env}.${phase}`);
    }
    assert.equal(resolveModeTarget("team", mode), `team.${env}.${phase}`);
    assert.equal(resolveModeTarget("agent", mode), `agent.${env}.${phase}`);
    await createModeCommand().action(f.ctx, env === "code" ? "agent.work" : "agent.code");
    assert.equal(f.ctx.mode, mode);
    assert.equal(f.calls.length, 0);
    assert.equal(sessionCreationOptions(f.ctx, "").mode, mode);
    assert.equal(sessionCreationOptions(f.ctx, "").project_dir, "/bound");
    assert.equal(sessionCreationOptions(f.ctx, "--work").project_dir, "");
    assert.equal(sessionCreationOptions(f.ctx, "--code /next").mode, `${role}.code.${phase}`);
  });
}
test("creation validates before changing session; persist preserves task text", async () => {
  for (const command of [createNewCommand(), createClearCommand()]) {
    const f = context("agent.code.normal");
    await command.action(f.ctx, "--work --code");
    assert.equal(f.calls.length, 0);
    f.ctx.validateDirPath = () => "not_found";
    await command.action(f.ctx, "--code /missing");
    assert.equal(f.calls.length, 0);
    f.ctx.request = async () => { throw new Error("offline"); };
    await assert.rejects(command.action(f.ctx, "--work"), /offline/);
    assert.deepEqual(f.state(), {project: "/bound", session: "old"});
  }
  const f = context("team.code.plan");
  await createPersistCommand().action(f.ctx, '--code "/a b" -- fix --verbose "all bugs"');
  assert.deepEqual(f.messages, ['fix --verbose "all bugs"']);
  assert.equal(f.calls[0].params.project_dir, "/a b");
  assert.equal(f.calls[0].params.mode, "team.code.plan");
  assert.throws(() => sessionCreationOptions(f.ctx, "--code", true), /Usage/);
});
test("workspace switches only after server success and preserves role and phase", async () => {
  const command = createWorkspaceCommand().subCommands.find(c => c.name === "set");
  const f = context("team.work.plan");
  f.ctx.request = async () => { throw new Error("offline"); };
  await command.action(f.ctx, "/next");
  assert.equal(f.state().project, "/bound");
  assert.equal(f.ctx.mode, "team.work.plan");
  f.ctx.request = async () => ({project_dir: "/next", work_mode: "code"});
  await command.action(f.ctx, "/next");
  assert.equal(f.state().project, "/next");
  assert.equal(f.ctx.mode, "team.code.plan");
});
test("team memory panel exposes documents and session plugin toggle", async () => {
  const dir = mkdtempSync(join(tmpdir(), "tui-doc-panel-"));
  const f = context("team.code.normal");
  f.ctx.getCurrentProjectDir = () => dir;
  f.ctx.request = async method => {
    if (method === "memory.list") return {project_dir: dir, files: [{path: join(dir, "USER.md"), kind: "profile", relative_path: "USER.md", exists: false}]};
    if (method === "memory.status") return {enabled: true, engine: "jiuwen", storage_mode: "document", project: "bound-key", team: "team-key", document_root: dir};
    return {memory_dir: dir, project_memory_dir: dir, directories: [{label: "User profile", path: dir}]};
  };
  const app = {getCommandContext: () => f.ctx, request: f.ctx.request, addItem: f.ctx.addItem, getSnapshot: () => ({sessionId: "old"})};
  const panel = new MemoryViewController(app, {requestRender: () => {}});
  try {
    await panel.open("status");
    assert.equal(panel.isOpen, true);
    assert.match(panel.buildLines(160).join("\n"), /bound-key/);
    assert.match(panel.buildLines(160).join("\n"), /team-key/);
    const toggles = panel.buildToggleItems({enabled: true, engine: "jiuwen"}, "team.code.normal");
    assert.deepEqual(toggles.map(item => item.value), ["memory_enabled", "memory_forbidden_enabled"]);
  } finally { rmSync(dir, {recursive: true, force: true}); }
});

test("plan action sends the request in the current environment and exits symmetrically", async () => {
  const { createPlanCommand } = await import("../dist/core/commands/builtins/plan.js");
  for (const role of ["agent", "team"]) for (const env of ["work", "code"]) {
    const f = context(`${role}.${env}.normal`);
    const sent = [];
    let entries = 0;
    f.ctx.sendMessage = (text, attachments, mode) => { sent.push({text, mode}); return "request"; };
    f.ctx.markPlanEntryFromSlashCommand = () => { entries += 1; };
    const command = createPlanCommand();
    await command.action(f.ctx, "prepare a migration plan");
    assert.deepEqual(sent, [{text: "prepare a migration plan", mode: `${role}.${env}.plan`}]);
    await command.action(f.ctx, "refine the plan");
    assert.equal(f.ctx.mode, `${role}.${env}.plan`);
    await command.action(f.ctx, "");
    assert.equal(f.ctx.mode, `${role}.${env}.normal`);
    assert.equal(entries, 2);
    await command.action(f.ctx, "open");
    assert.equal(f.ctx.mode, `${role}.${env}.plan`);
    assert.equal(sent.length, 2);
  }
});

test("running team mode switch preserves state on cancellation and failed confirmation", async () => {
  const { switchMode } = await import("../dist/core/commands/builtins/mode.js");
  const f = context("team.code.normal");
  f.ctx.hasRunningTeamTasks = () => true;
  f.ctx.askQuestions = async () => [{selected_options: ["取消切换"]}];
  assert.equal(await switchMode(f.ctx, "agent.code.normal"), false);
  assert.equal(f.ctx.mode, "team.code.normal");
  assert.equal(f.calls.length, 0);
  f.ctx.askQuestions = async () => { throw new Error("confirmation unavailable"); };
  await assert.rejects(switchMode(f.ctx, "agent.code.normal"), /confirmation unavailable/);
  assert.equal(f.ctx.mode, "team.code.normal");
  assert.equal(f.calls.length, 0);
  f.ctx.askQuestions = async () => [{selected_options: ["中断任务并切换"]}];
  assert.equal(await switchMode(f.ctx, "agent.code.normal"), true);
  assert.deepEqual(f.calls, [{method: "chat.interrupt", params: {intent: "cancel", mode: "team.code.normal"}}]);
  assert.equal(f.ctx.mode, "agent.code.normal");
});

test("new, clear and persist reject busy sessions without changing project or mode", async () => {
  for (const command of [createNewCommand(), createClearCommand(), createPersistCommand()]) {
    const f = context("team.code.plan");
    f.ctx.isProcessing = true;
    await command.action(f.ctx, "--work next task");
    assert.equal(f.calls.length, 0);
    assert.equal(f.messages.length, 0);
    assert.equal(f.ctx.mode, "team.code.plan");
    assert.deepEqual(f.state(), {project: "/bound", session: "old"});
    assert.match(JSON.stringify(f.items), /busy/);
  }
});


test("persist sends its first turn with the newly created mode, not the old context snapshot", async () => {
  for (const [oldMode, args, expected] of [
    ["agent.code.normal", "--work first task", "agent.work.normal"],
    ["team.work.plan", "--code /next -- first task", "team.code.plan"],
  ]) {
    const f = context(oldMode);
    const sent = [];
    f.ctx.setMode = () => {};
    f.ctx.sendMessage = (text, attachments, mode) => { sent.push({text, mode}); return "request"; };
    await createPersistCommand().action(f.ctx, args);
    assert.deepEqual(sent, [{text: "first task", mode: expected}]);
    assert.equal(f.calls[0].params.persist_session, true);
    assert.equal(f.calls[0].params.mode, expected);
  }
});

test("memory and mem enter the same four screen tabs", async () => {
  const { AppScreen } = await import("../dist/ui/app-screen.js");
  const { CommandService } = await import("../dist/core/commands/CommandService.js");
  const { createMemoryCommand } = await import("../dist/core/commands/builtins/memory.js");
  const commands = new CommandService();
  commands.register([createMemoryCommand()]);
  const opened = [];
  const screen = Object.create(AppScreen.prototype);
  Object.assign(screen, {
    configEditorState: null, modelList: null, commands,
    expandPastedText: text => text,
    buildOutgoingMessage: content => ({content, attachments: []}),
    editor: {addToHistory: () => {}, setText: () => {}},
    state: {recordActivity: () => {}, getSnapshot: () => ({sessionId: "memory-alias"}), addItem: () => {}},
    ensureMvController: () => ({open: async tab => opened.push(tab)}),
  });
  for (const name of ["memory", "mem"]) {
    await screen.handleSubmit(`/${name}`);
    for (const tab of ["edit", "status", "toggle", "open"]) await screen.handleSubmit(`/${name} ${tab}`);
  }
  assert.deepEqual(opened, ["edit", "edit", "status", "toggle", "open", "edit", "edit", "status", "toggle", "open"]);
});


test("work creation clears the old project even when metadata restoration fails", async () => {
  for (const command of [createNewCommand(), createClearCommand(), createPersistCommand()]) {
    const f = context("agent.code.normal");
    f.ctx.restoreHistory = async () => { throw new Error("metadata unavailable"); };
    const run = command.action(f.ctx, command.name === "persist" ? "--work -- first task" : "--work");
    if (command.name === "persist") {
      await run;
      assert.match(f.items.at(-1).content, /first task was not sent/);
      assert.deepEqual(f.messages, []);
    } else {
      await assert.rejects(run, /metadata unavailable/);
    }
    assert.deepEqual(f.state(), {project: "", session: "new"});
    assert.equal(f.ctx.mode, "agent.work.normal");
  }
});

test("metadata failure clears history and stops before loading pages", async () => {
  const { CliPiAppState } = await import("../dist/app-state.js");
  const state = new CliPiAppState({send() {}, disconnect() {}}, "restore-target");
  const calls = [];
  state.request = async method => { calls.push(method); throw new Error("offline"); };
  state.historyEntries = [{content: "old session"}];
  state.historyTotalPages = 8;
  await assert.rejects(state.restoreHistory("restore-target"), /history was not restored|历史未恢复/);
  assert.deepEqual(state.historyEntries, []);
  assert.equal(state.historyTotalPages, null);
  assert.deepEqual(calls, ["session.get_metadata"]);
});

test("simplify points work sessions to a new coding session", async () => {
  const { createSimplifyCommand } = await import("../dist/core/commands/builtins/simplify.js");
  for (const language of ["zh", "en"]) {
    const f = context("agent.work.normal");
    f.ctx.preferredLanguage = language;
    await createSimplifyCommand().action(f.ctx, "");
    assert.match(f.items.at(-1).content, /\/new --code/);
    assert.equal(f.calls.length, 0);
  }
});


test("unavailable Local documents show a diagnostic and preserve session toggles", async () => {
  const { createMemoryCommand } = await import("../dist/core/commands/builtins/memory.js");
  const f = context("team.code.normal");
  f.ctx.request = async (method, params) => {
    f.calls.push({method, params});
    if (method === "memory.status") return {
      enabled: true, engine: "jiuwen", storage_mode: "document",
      document_error: "Local Memory is unavailable",
    };
    if (method === "memory.toggle") return {old_value: true, new_value: false};
    throw new Error("Local Memory is unavailable");
  };
  const app = {getCommandContext: () => f.ctx, request: f.ctx.request, addItem: f.ctx.addItem,
    getSnapshot: () => ({sessionId: "old"})};
  const panel = new MemoryViewController(app, {requestRender: () => {}});
  await panel.open("status");
  assert.match(panel.buildLines(160).join("\n"), /Local Memory is unavailable/);
  panel.close();
  await panel.open("toggle");
  assert.match(panel.buildLines(160).join("\n"), /memory_enabled/);
  panel.close();
  const toggle = createMemoryCommand().subCommands.find(command => command.name === "toggle");
  await toggle.action(f.ctx, "memory_enabled");
  const last = f.calls.slice(-2);
  assert.equal(last[0].method, "memory.status");
  assert.equal(last[0].params.selection_only, true);
  assert.equal(last[1].method, "memory.toggle");
  assert.equal(last[1].params.key, "memory_enabled");
});


test("refreshing a toggle keeps the document scope on the status tab", async () => {
  const f = context("agent.code.normal");
  f.ctx.request = async (method, params) => {
    if (method === "memory.status") return params.selection_only
      ? {enabled: false, engine: "jiuwen", storage_mode: "document"}
      : {enabled: true, engine: "jiuwen", storage_mode: "document", document_root: "/actual-documents", project: "bound-project"};
    if (method === "memory.toggle") return {needs_restart: false};
    if (method === "memory.list") return {files: [], project_dir: "/bound"};
    return {};
  };
  const app = {getCommandContext: () => f.ctx, request: f.ctx.request, addItem: f.ctx.addItem,
    getSnapshot: () => ({sessionId: "old"})};
  const panel = new MemoryViewController(app, {requestRender: () => {}});
  await panel.open("toggle");
  await panel.handleSelect("toggle", {value: "memory_enabled", label: "Memory"}, f.ctx.mode, "/bound");
  assert.equal(panel.state.statusPayload.enabled, false);
  panel.switchTab(-1);
  const rendered = panel.buildLines(160).join("\n");
  assert.match(rendered, /actual-documents/);
  assert.match(rendered, /bound-project/);
  panel.close();
});
