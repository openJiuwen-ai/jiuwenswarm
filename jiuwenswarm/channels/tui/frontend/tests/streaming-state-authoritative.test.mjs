/**
 * The local streaming state must be authoritative-safe:
 * - a request that already delivered chat.final must not be revived by late
 *   delta/reasoning frames (that used to park the UI in Responding forever);
 * - a Responding stretch with no terminal frame must end at a hard bound;
 * - a fresh chat.processing_status(idle) must stop the next submit from
 *   pretending to stop a round that no longer exists.
 */

import assert from "node:assert/strict";

import { CliPiAppState } from "../dist/app-state.js";

class FakeWsClient {
  requests = [];
  frames = [];

  async request(id, method, params) {
    this.requests.push({ id, method, params });
    if (method === "session.create") {
      return {
        type: "res",
        id,
        ok: true,
        payload: { session_id: params.session_id, mode: "code.normal", created: true },
      };
    }
    return { type: "res", id, ok: true, payload: {} };
  }

  send(frame) {
    this.frames.push(frame);
  }

  disconnect() {}
}

async function newState() {
  const client = new FakeWsClient();
  const state = new CliPiAppState(client, "tui_streaming_state");
  state.connectionStatus = "connected";
  state.initializeBootSession();
  for (let attempt = 0; attempt < 20 && state.bootSessionCreation; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  return { client, state };
}

function deliver(state, event, payload) {
  // Real frames carry the session id; chat.processing_status without one is
  // dropped by design so a stray status cannot flip another session's UI.
  state.handleFrame({
    type: "event",
    event,
    payload: { session_id: state.getSnapshot().sessionId, ...payload },
  });
}

function streamingStateOf(state) {
  return state.getSnapshot().streamingState;
}

// 1. A late delta for a finalized request must not resurrect Responding.
{
  const { state } = await newState();
  deliver(state, "chat.delta", { request_id: "req-1", content: "hello" });
  assert.notEqual(streamingStateOf(state), "idle", "delta starts the turn");

  deliver(state, "chat.final", { request_id: "req-1", content: "hello" });
  assert.equal(streamingStateOf(state), "idle", "final ends the turn");

  deliver(state, "chat.delta", { request_id: "req-1", content: " late" });
  assert.equal(streamingStateOf(state), "idle", "late delta is dropped");
}

// 2. Same for a late reasoning frame.
{
  const { state } = await newState();
  deliver(state, "chat.reasoning", { request_id: "req-2", content: "thinking" });
  deliver(state, "chat.final", { request_id: "req-2", content: "done" });
  assert.equal(streamingStateOf(state), "idle");

  deliver(state, "chat.reasoning", { request_id: "req-2", content: "late thought" });
  assert.equal(streamingStateOf(state), "idle", "late reasoning is dropped");
}

// 3. The latch is per request: the next turn still works.
{
  const { state } = await newState();
  deliver(state, "chat.delta", { request_id: "req-3a", content: "one" });
  deliver(state, "chat.final", { request_id: "req-3a", content: "one" });

  deliver(state, "chat.delta", { request_id: "req-3b", content: "two" });
  assert.notEqual(streamingStateOf(state), "idle", "a new request still streams");
}

// 4. Server says idle -> submit does not send a cancel for a round that is gone.
{
  const { client, state } = await newState();
  deliver(state, "chat.delta", { request_id: "req-4", content: "streaming" });
  deliver(state, "chat.processing_status", { is_processing: false });
  assert.equal(state.getSnapshot().isProcessing, false, "server idle wins over local state");

  const before = client.frames.length;
  const requestId = state.sendMessage("next question");
  assert.ok(requestId, "send succeeded");
  const sent = client.frames.slice(before).map((frame) => frame.method ?? frame.payload?.method);
  assert.equal(
    sent.includes("chat.interrupt"),
    false,
    "no chat.interrupt preamble when the server is already idle",
  );
}

// 5. Terminal evidence converges a stale local state (no blind timer).
{
  const { state } = await newState();
  deliver(state, "chat.delta", { request_id: "req-5", content: "streaming" });
  // Server said idle; the frame itself already moves state, so drive the
  // convergence path directly to cover the case where it was clobbered.
  deliver(state, "chat.processing_status", { is_processing: false });
  deliver(state, "chat.delta", { request_id: "req-5", content: "late" });
  state.setStreamingStateInternal("responding");
  assert.equal(streamingStateOf(state), "responding", "stale local state restored");

  state.convergeToIdleIfServerIdle();
  assert.equal(streamingStateOf(state), "idle", "evidence converges the stale state");
}

// 6. A silent running turn is NOT converged: no terminal evidence, no change.
{
  const { state } = await newState();
  deliver(state, "chat.delta", { request_id: "req-6", content: "long task" });
  state.convergeToIdleIfServerIdle();
  assert.equal(streamingStateOf(state), "responding", "silent long task is untouched");
}

// 7. After a locally submitted round, the stale server idle must not mask
//    isProcessing for up to the 30s trust window (busy guards stay closed).
{
  const { state } = await newState();
  deliver(state, "chat.processing_status", { is_processing: false });
  assert.equal(state.getSnapshot().isProcessing, false, "server idle reported");

  state.sendMessage("new question");
  assert.equal(state.getSnapshot().isProcessing, true, "locally submitted round is busy");

  deliver(state, "chat.delta", { request_id: "req-7", content: "streaming" });
  assert.equal(state.getSnapshot().isProcessing, true, "new round stays busy on delta");
}

// 8. A late delta that resurrects Responding after the idle frame must still
//    converge: the re-armed timer drives the real frame path (no direct calls).
{
  const { state } = await newState();
  deliver(state, "chat.delta", { request_id: "req-8", content: "streaming" });
  deliver(state, "chat.processing_status", { is_processing: false });
  assert.equal(streamingStateOf(state), "idle", "idle frame converges the round");

  // chat.final was dropped, but a late delta arrives and flips Responding back.
  deliver(state, "chat.delta", { request_id: "req-8", content: "late" });
  assert.equal(streamingStateOf(state), "responding", "late delta resurrects responding");

  await new Promise((resolve) => setTimeout(resolve, 3_400));
  assert.equal(streamingStateOf(state), "idle", "re-armed timer converges the stale state");
}

console.log("streaming-state-authoritative.test.mjs passed");
// Watchdog timers stay armed for a live session; end the test process anyway.
process.exit(0);
