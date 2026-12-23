import i18n from '../../../channels/web/frontend/src/i18n';
import { DuplexFailureState, formatDuplexFailure, isDuplexFailure, type DuplexFailure } from './duplexFailure';
import { createElement, useSyncExternalStore } from "react";
import { toast } from "../../../channels/web/frontend/src/components/ui/Toast/toastStore";

import type { VideoLivePanelHandle } from "./VideoLivePanel";
import { isTaskDuplexScreenSharingEnabled } from "../../../channels/web/frontend/src/features/taskFullDuplex/mediaPreferences";
import { ApplicationFailureNotice } from '../../../channels/web/frontend/src/applicationPlugins/ApplicationFailureNotice';
import { useChatStore } from "../../../channels/web/frontend/src/stores/chatStore";
import { answerApplicationQuestion } from "../../../channels/web/frontend/src/applicationPlugins/taskProgressStore";
import type { UserAnswer } from "../../../channels/web/frontend/src/types";

export async function answerDuplexQuestion(sessionId: string, name: string, args: Record<string, unknown>) {
  const card = useChatStore.getState().getRuntime(sessionId)?.pendingQuestions[0];
  if (!card || (args.job_id && card.duplexJobId !== args.job_id)
      || (args.interaction_id && card.request_id !== args.interaction_id))
    throw new Error("This card is no longer pending; query again");
  if (card.source === "permission_interrupt")
    throw new Error("Permission requests require a manual click on the on-screen card");
  if (card.source !== "confirm_interrupt" && !["", "ask_user", "ask_user_interrupt"].includes(card.source || ""))
    throw new Error("This interaction requires the existing non-voice interaction channel");
  if (name === "jiuwen_form_answer" && card.source !== "ask_user_interrupt")
    throw new Error("Select a pending information form before answering");
  if (!Array.isArray(args.answers)) throw new Error("answers must be an array");
  const answers: UserAnswer[] = args.answers.map((item, index) => {
    const question = card.questions[index];
    if (!question) throw new Error("Answer does not match the pending question");
    const answer = (typeof item === "string" ? { custom_input: item, selected_options: [] } : item) as
      Partial<UserAnswer> & { answer?: string };
    if (!answer || typeof answer !== "object") throw new Error("Invalid answer");
    if (card.source === "confirm_interrupt") {
      const selected = typeof item === "string" ? [item] : answer.selected_options;
      const labels = question.options?.map(option => typeof option === "string" ? option : option.label) || [];
      if (!Array.isArray(selected) || selected.length !== 1 || !labels.includes(selected[0]))
        throw new Error("Approval answer must be one of the card options");
      return { question: question.question, selected_options: selected, card_id: question.card_id };
    }
    return { question: question.question, card_id: question.card_id, selected_options: answer.selected_options || [],
      custom_input: answer.custom_input ?? answer.answer ?? "" };
  });
  const accepted = await answerApplicationQuestion(sessionId, card.request_id, answers, card.source);
  return { state: accepted ? "accepted" : "rejected", applied: false,
    interaction_id: card.request_id, message: "Submission receipt only; completion follows the original chat events." };
}

export type TaskFullDuplexRuntimeState = "idle" | "starting" | "active";

interface TaskFullDuplexRuntimeSnapshot {
  state: TaskFullDuplexRuntimeState;
  sessionId: string | null;
  error: string;
  failure: DuplexFailure | null;
  microphoneMuted: boolean;
  speakerMuted: boolean;
  screenSharing: boolean;
}

let controller: VideoLivePanelHandle | null = null;
let bindSession: ((sessionId: string) => string | Promise<string>) | null = null;
let cancelSessionTasks: ((sessionId: string) => Promise<void>) | null = null;
let startGeneration = 0;
let createConversation: ((title: string) => Promise<string | null>) | undefined;
let pendingConversation: Promise<string | null> | undefined;

/** Allocate a native conversation only after useful user input arrives. */
export async function ensureTaskFullDuplexConversation(text?: string): Promise<string | null> {
  if (snapshot.state === "idle") return null;
  if (snapshot.sessionId && snapshot.sessionId !== "new") return snapshot.sessionId;
  if (pendingConversation) return pendingConversation;
  if (!text?.trim() || !/[\p{L}\p{N}]/u.test(text) || !createConversation) return null;
  const generation = startGeneration;
  const ensure = createConversation;
  const pending = (async () => {
    const sessionId = await ensure(text.trim());
    if (generation !== startGeneration) return null;
    if (!sessionId || sessionId === "new") throw new Error("无法创建全双工对话，请重试。");
    await bindSession?.(sessionId);
    if (generation !== startGeneration) return null;
    publish({ sessionId });
    createConversation = undefined;
    return sessionId;
  })();
  pendingConversation = pending;
  try {
    return await pending;
  } finally {
    if (pendingConversation === pending) pendingConversation = undefined;
  }
}
// What the media panel last reported, and which start it belonged to. The panel
// re-sends its state on every parent render, so only a change moves the run;
// an idle that ends a run the store already stopped must not clear a newer
// start and its sessionId (#5825).
let panelState: TaskFullDuplexRuntimeState = "idle";
let panelGeneration = 0;
let snapshot: TaskFullDuplexRuntimeSnapshot = {
  state: "idle",
  sessionId: null,
  error: "",
  failure: null,
  microphoneMuted: false,
  speakerMuted: false,
  screenSharing: false,
};
const listeners = new Set<() => void>();
let errorToast: number | null = null;

function closeErrorToast(): void {
  const previous = errorToast;
  errorToast = null;
  if (previous !== null) toast.close(previous);
}

function publish(update: Partial<Omit<TaskFullDuplexRuntimeSnapshot, 'error'>>): void {
  const next = { ...snapshot, ...update };
  next.error = next.failure ? formatDuplexFailure(next.failure, i18n.t.bind(i18n)) : '';
  const changedFailure = JSON.stringify(next.failure) !== JSON.stringify(snapshot.failure);
  if (!changedFailure) next.failure = snapshot.failure;
  if (Object.keys(next).every(key => next[key as keyof typeof next] === snapshot[key as keyof typeof snapshot])) return;
  if (changedFailure) {
    const sameEvent = Boolean(next.failure?.id && next.failure.id === snapshot.failure?.id);
    if (!sameEvent) closeErrorToast();
    if (next.failure) {
      const shownFailure = next.failure;
      const key = toast.open({
        ...(shownFailure.id ? {id:`duplex-failure:${shownFailure.id}`} : {}),
        content: createElement(ApplicationFailureNotice, { failure: shownFailure }),
        variant: "error", duration: 0, wide: true,
        onClose: () => {
          if (errorToast !== key) return;
          errorToast = null;
          if (snapshot.failure === shownFailure) publish({ failure: null });
        },
      });
      errorToast = key;
    }
  }
  snapshot = next;
  listeners.forEach(listener => listener());
}

// Keep button titles current too; the notice renders from the same object via useTranslation.
i18n.on('languageChanged', () => publish({}));

export function getTaskFullDuplexRun(): number { return startGeneration; }
export function getTaskFullDuplexRuntimeSnapshot(): TaskFullDuplexRuntimeSnapshot { return snapshot; }

function runtimeFailure(operation: string, error: unknown, to?: string): DuplexFailure {
  const state = new DuplexFailureState({ run: startGeneration });
  state.transition('runtime', snapshot.state);
  return state.failure('runtime', operation, error, to);
}

export function registerTaskFullDuplexController(
  next: VideoLivePanelHandle | null,
  nextBindSession?: ((sessionId: string) => string | Promise<string>) | null,
  nextCancelSessionTasks?: ((sessionId: string) => Promise<void>) | null,
): void {
  controller = next;
  bindSession = next ? (nextBindSession ?? null) : null;
  cancelSessionTasks = next ? (nextCancelSessionTasks ?? null) : null;
}

const IDLE_RUN = {
  state: "idle",
  sessionId: null,
  microphoneMuted: false,
  speakerMuted: false,
  screenSharing: false,
} as const;

export function setTaskFullDuplexRuntimeState(
  state: TaskFullDuplexRuntimeState,
): void {
  if (state === panelState) return;
  panelState = state;
  if (state !== "idle") {
    panelGeneration = startGeneration;
    publish({ state });
  } else if (panelGeneration === startGeneration) {
    publish(IDLE_RUN);
  }
}

export function setTaskFullDuplexRuntimeFailure(failure: DuplexFailure | null): void {
  if (failure && !isDuplexFailure(failure)) failure = runtimeFailure('report_error', failure);
  if (failure?.revision && failure.id !== snapshot.failure?.id) return;
  if (failure?.id && failure.id === snapshot.failure?.id && (failure.revision || 0) < (snapshot.failure.revision || 0)) return;
  if (failure?.scope?.run !== undefined && failure.scope.run !== startGeneration) return;
  if (failure?.scope?.sessionId && snapshot.sessionId && failure.scope.sessionId !== snapshot.sessionId) return;
  publish({ failure });
}

/** Drops an idle session's error and its toast, e.g. when another conversation opens. */
export function clearTaskFullDuplexError(): void {
  if (snapshot.state !== "idle" || !snapshot.error) return;
  publish({ failure: null });
}

export async function startTaskFullDuplex(
  sessionId?: string,
  ensureSession?: (title: string) => Promise<string | null>,
): Promise<void> {
  if (!controller) {
    publish({ state: 'idle', failure: runtimeFailure('start_session', { code: 'not_ready', message: 'Duplex controller is not ready' }) });
    return;
  }
  // End the old media run before binding the replacement conversation.
  if (snapshot.state !== "idle") stopTaskFullDuplex();
  const generation = ++startGeneration;
  createConversation = ensureSession;
  pendingConversation = undefined;
  publish({ state: "starting", sessionId: sessionId ?? null, failure: null });
  try {
    // An existing Designer session must save its graph before voice input can
    // bind to it. Keep creation of a new conversation lazy until first speech.
    if (sessionId && sessionId !== "new" && ensureSession) {
      const readyId = await ensureSession('');
      if (generation !== startGeneration) return;
      if (readyId !== sessionId) {
        publish(IDLE_RUN);
        return;
      }
    }
    const searchSessionId = sessionId && sessionId !== "new" ? await bindSession?.(sessionId) : undefined;
    if (generation !== startGeneration) return;
    const started = await controller.startScreenDuplex(
      searchSessionId,
      isTaskDuplexScreenSharingEnabled(),
    );
    if (generation !== startGeneration) return;
    if (!started) publish(IDLE_RUN);
  } catch (error) {
    if (generation !== startGeneration) return;
    publish({
      state: "idle",
      sessionId: null,
      failure: runtimeFailure('start_session', error, 'idle'),
    });
  }
}

export function stopTaskFullDuplex(): void {
  startGeneration += 1;
  createConversation = undefined;
  pendingConversation = undefined;
  let failure: DuplexFailure | null = null;
  try { controller?.stop(); }
  catch (error) { failure = runtimeFailure('stop_session', error, 'idle'); }
  publish({ ...IDLE_RUN, failure });
}

// User exit also cancels this conversation's tasks; internal restarts use stopTaskFullDuplex (#5527).
export function exitTaskFullDuplex(): void {
  const sessionId = snapshot.sessionId;
  const cancel = cancelSessionTasks;
  stopTaskFullDuplex();
  if (!sessionId || !cancel) return;
  const run = startGeneration;
  void cancel(sessionId).catch((error: unknown) => {
    const state = new DuplexFailureState({ run, sessionId });
    setTaskFullDuplexRuntimeFailure(state.failure('task', 'cancel_session', error));
  });
}

export function toggleTaskDuplexMicrophone(): void {
  if (!controller || snapshot.state !== "active") return;
  const muted = !snapshot.microphoneMuted;
  try {
    controller.setMicrophoneMuted(muted);
    publish({ microphoneMuted: muted });
  } catch (error) {
    const state = new DuplexFailureState({run:startGeneration});
    state.transition('input',controller?.getDiagnosticState?.('input') || 'unknown');
    setTaskFullDuplexRuntimeFailure(state.failure('input','mute_microphone',error));
  }
}

export function toggleTaskDuplexSpeaker(): void {
  if (!controller || snapshot.state !== "active") return;
  const muted = !snapshot.speakerMuted;
  try {
    controller.setSpeakerMuted(muted);
    publish({ speakerMuted: muted });
  } catch (error) {
    const state = new DuplexFailureState({run:startGeneration});
    state.transition('playback',controller?.getDiagnosticState?.('playback') || 'unknown');
    setTaskFullDuplexRuntimeFailure(state.failure('playback','mute_speaker',error));
  }
}

export function setTaskDuplexScreenSharing(sharing: boolean): void {
  publish({ screenSharing: sharing });
}

export function startTaskDuplexScreenSharing(): void {
  if (!controller || snapshot.state !== "active" || snapshot.screenSharing) return;
  const run = startGeneration;
  const panel = controller;
  void Promise.resolve().then(() => {
    if (run === startGeneration) return panel.startScreenSharing();
  }).catch(error => {
    const state = new DuplexFailureState({ run });
    state.transition('screen',panel.getDiagnosticState?.('screen') || 'unknown');
    setTaskFullDuplexRuntimeFailure(state.failure('screen', 'getDisplayMedia', error));
  });
}

export function stopTaskDuplexScreenSharing(): void {
  try { controller?.stopScreenSharing(); }
  catch (error) {
    const state = new DuplexFailureState({run:startGeneration});
    state.transition('screen',controller?.getDiagnosticState?.('screen') || 'unknown');
    setTaskFullDuplexRuntimeFailure(state.failure('screen','stop_screen',error));
  }
}

export function useTaskFullDuplexRuntime(): TaskFullDuplexRuntimeSnapshot {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => snapshot,
    () => snapshot,
  );
}
