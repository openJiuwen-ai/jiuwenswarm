import type { Entry, Failure } from '../conversationModel';
import { copy, type DocumentCopy } from '../copy';
import type { UndoState } from '../paneController';
import type { OpenDocument } from '../sessionFacade';
import { activityGroup, running, tickSeconds, type Step } from './activity';
import { h, syncChildren } from './dom';
import type { ToolCards } from './editCards';
import { writeClipboard } from './clipboard';
import { icon, type IconName } from './icons';
import { renderMarkdown } from './markdown';

/** How close to the end a reader must be for the transcript to follow new text. */
const FOLLOW_THRESHOLD_PX = 72;
/** Relative to the page, which the desktop serves under `/office/`. */
const BEE = 'assets/bee.png';
/** How long Copy shows that it copied. */
const COPIED_MS = 2000;

/** What a finished turn offers under its reply: the reply to copy, and the turn's changes to undo. */
interface TurnEnd { reply: string; changes?: string }

/**
 * A transcript item: one entry, a run of steps shown as one timeline, the
 * cards under a finished call, the actions under a finished turn, or the dots
 * while the agent works unseen.
 */
type Item =
  | { id: string; entry: Exclude<Entry, Step | { kind: 'changes' }> }
  | { id: string; steps: Step[] }
  | { id: string; cards: Extract<Step, { kind: 'tool' }> }
  | { id: string; end: TurnEnd }
  | { id: string; thinking: true };

function isStep(entry: Entry): entry is Step {
  return entry.kind === 'tool' || entry.kind === 'outgoing';
}

/** A turn starts at a message to the agent; it ends at the next one, or when the agent is done. */
function items(
  entries: readonly Entry[], working: boolean, openReply: string | undefined, cards: ToolCards | undefined,
): Item[] {
  const result: Item[] = [];
  let turn = { id: 'start', end: { reply: '' } as TurnEnd };
  const close = (): void => {
    if (turn.end.reply || turn.end.changes) result.push({ id: `end:${turn.id}`, end: turn.end });
  };
  for (const entry of entries) {
    if (entry.kind === 'user' || entry.kind === 'incoming') {
      close();
      turn = { id: entry.id, end: { reply: '' } };
    }
    if (entry.kind === 'changes') {
      turn.end.changes = entry.id;
      continue;
    }
    if (entry.kind === 'assistant' && entry.text) {
      turn.end.reply = turn.end.reply ? `${turn.end.reply}\n\n${entry.text}` : entry.text;
    }
    const last = result.at(-1);
    if (!isStep(entry)) result.push({ id: entry.id, entry });
    else if (last && 'steps' in last) last.steps.push(entry);
    else result.push({ id: entry.id, steps: [entry] });
    if (entry.kind === 'tool' && entry.status === 'done' && entry.args && cards?.tools.has(entry.name)) {
      result.push({ id: `cards:${entry.id}`, cards: entry });
    }
  }
  if (!working) close();
  else if (unseen(entries.at(-1), openReply)) result.push({ id: 'thinking', thinking: true });
  return result;
}

/** Nothing on screen moves while the agent works: no step runs and no reply streams. */
function unseen(last: Entry | undefined, openReply: string | undefined): boolean {
  if (last && isStep(last)) return !running(last);
  return !(last?.kind === 'assistant' && last.id === openReply && last.text);
}

export interface TranscriptState {
  entries: readonly Entry[];
  documents: ReadonlyMap<string, OpenDocument>;
  /** The reply that streams now. */
  openReply?: string;
  /** The agent works on a turn and waits for no answer. */
  working: boolean;
  /** What the dots say while the agent works unseen: it compacts the conversation, or nothing has come for a while. */
  hint?: string;
  /** Since when (ms) the model reasons unseen, which the dots count up when there is no hint. */
  reasoningSince?: number;
  loadingHistory: boolean;
  /** The conversation has turns before the shown ones, which the reader gets at the top. */
  earlier: boolean;
  /** Whether a suggestion of the empty conversation can go to the composer. */
  canSuggest: boolean;
  undo: UndoState;
  /** The failure that offers its retry. */
  retry?: string;
}

/** The user's actions on a turn's undo, and a failure's way out. */
export interface TranscriptActions {
  undo: (card: string, overwrite?: boolean) => void;
  cancelUndo: () => void;
  retry: () => void;
  newConversation: () => void;
  loadEarlier: () => void;
}

/**
 * The conversation. An item is rebuilt only when what it shows changed, so a
 * streaming reply redraws that reply alone. It is not a live region: a
 * streamed reply would be read out again on every delta, so the pane announces
 * through its own region instead.
 */
export class Transcript {
  readonly element = h('div', { class: 'transcript', role: 'region', 'aria-label': copy.transcript, tabindex: '0' });
  private rendered = new Map<string, { signature: unknown[]; node: HTMLElement }>();
  /** Groups the user opened; the others stay one line. */
  private readonly groupOverride = new Map<string, boolean>();
  private openStep: string | undefined;
  /** The turn whose reply was just copied. */
  private copied: string | undefined;
  private copiedTimer: ReturnType<typeof setTimeout> | undefined;
  private last: TranscriptState | undefined;
  /** The earliest entry shown when the transcript last asked for the turns before it. */
  private filledFrom: unknown;
  private readonly loading = h('p', { class: 'transcript-loading' }, copy.loadingHistory);
  private readonly suggestions: HTMLButtonElement[];
  private readonly welcomeNode: HTMLElement;

  constructor(
    words: DocumentCopy, suggest: (text: string) => void, private readonly actions: TranscriptActions,
    private readonly cards?: ToolCards,
  ) {
    this.suggestions = words.suggestions.map(text => h('button', {
      type: 'button', class: 'suggestion', onclick: () => suggest(text),
    }, text));
    this.welcomeNode = h('div', { class: 'welcome' },
      h('img', { class: 'welcome-mascot', src: BEE, alt: '', width: '80', height: '80' }),
      h('h2', { class: 'welcome-title' }, copy.welcomeTitle),
      h('p', { class: 'welcome-body' }, words.welcomeBody),
      h('div', { class: 'suggestions' }, ...this.suggestions));
    this.element.addEventListener('scroll', () => {
      if (this.element.scrollTop === 0 && this.last?.earlier) actions.loadEarlier();
    });
  }

  update(state: TranscriptState): void {
    const [firstBefore] = this.last?.entries ?? [];
    this.last = state;
    const { element } = this;
    const following = element.scrollHeight - element.scrollTop - element.clientHeight <= FOLLOW_THRESHOLD_PX;
    const fromBottom = element.scrollHeight - element.scrollTop;
    const focusKey = document.activeElement?.closest('[data-key]')?.getAttribute('data-key');
    const next = new Map<string, { signature: unknown[]; node: HTMLElement }>();
    const nodes = items(state.entries, state.working, state.openReply, this.cards).map(item => {
      const signature = this.signature(item, state);
      const before = this.rendered.get(item.id);
      const node = before && sameSignature(before.signature, signature) ? before.node : this.itemNode(item, state);
      next.set(item.id, { signature, node });
      return node;
    });
    this.rendered = next;
    if (!nodes.length) nodes.push(state.loadingHistory ? this.loading : this.welcome(state.canSuggest));
    syncChildren(element, nodes);
    if (focusKey && !element.contains(document.activeElement)) {
      element.querySelector<HTMLElement>(`[data-key="${CSS.escape(focusKey)}"]`)?.focus();
    }
    if (following) element.scrollTop = element.scrollHeight;
    // Earlier turns came in above the reader, who stays where they were.
    else if (firstBefore && state.entries[0] !== firstBefore && state.entries.includes(firstBefore)) {
      element.scrollTop = element.scrollHeight - fromBottom;
    }
    // Turns too short to scroll give the reader no top to reach. Asked once for each earliest turn: a page that failed
    // is asked for again once the turns change, not at once.
    if (state.earlier && element.clientHeight > 0 && element.scrollHeight <= element.clientHeight
      && state.entries[0] !== this.filledFrom) {
      this.filledFrom = state.entries[0];
      this.actions.loadEarlier();
    }
  }

  /** The running steps' seconds move on. */
  tick(now: number): void {
    tickSeconds(this.element, now);
  }

  private rerender(): void {
    if (this.last) this.update(this.last);
  }

  private signature(item: Item, state: TranscriptState): unknown[] {
    if ('entry' in item) {
      return [item.entry, state.openReply === item.id, state.retry === item.id, this.copied === item.id];
    }
    if ('thinking' in item) return [state.hint, state.reasoningSince];
    if ('cards' in item) return [item.cards.args, this.cards?.version()];
    if ('end' in item) {
      const { reply, changes } = item.end;
      const { offers, confirm } = state.undo;
      return [reply, changes, changes !== undefined && offers.has(changes), changes !== undefined && confirm === changes,
        this.copied === item.id];
    }
    return [...item.steps, state.documents, this.groupOverride.get(item.id),
      item.steps.some(step => step.id === this.openStep) ? this.openStep : null];
  }

  private itemNode(item: Item, state: TranscriptState): HTMLElement {
    if ('steps' in item) {
      return activityGroup(item.id, item.steps, {
        documents: state.documents,
        expanded: this.groupOverride.get(item.id) ?? false,
        openStep: this.openStep,
        toggleGroup: () => {
          this.groupOverride.set(item.id, !this.groupOverride.get(item.id));
          this.rerender();
        },
        toggleStep: id => {
          this.openStep = this.openStep === id ? undefined : id;
          this.rerender();
        },
      });
    }
    if ('cards' in item) return this.cards?.render(item.cards.id, item.cards.args ?? {}) ?? h('div', { hidden: true });
    if ('thinking' in item) {
      return h('div', { class: 'entry thinking', role: 'img', 'aria-label': state.hint ?? copy.thinking },
        h('span'), h('span'), h('span'), thinkingHint(state));
    }
    if ('end' in item) {
      return turnActions(item.id, item.end, state.undo, this.copied === item.id, {
        ...this.actions, copy: () => void this.copy(item.id, item.end.reply),
      });
    }
    const { entry } = item;
    if (entry.kind === 'notice' && entry.failure) return this.failureNode(entry, entry.failure, state.retry === entry.id);
    return entryNode(entry, state.openReply === item.id);
  }

  /** A failure in its plain words, and its way out: retry while offered, a new conversation, or the details. */
  private failureNode(entry: { id: string; text: string }, failure: Failure, canRetry: boolean): HTMLElement {
    const { action, detail } = failure;
    const copied = this.copied === entry.id;
    const ways = {
      retry: { label: copy.retry, run: this.actions.retry },
      newConversation: { label: copy.newConversation, run: this.actions.newConversation },
      copyDetails: { label: copied ? copy.copied : copy.copyDetails, run: () => void this.copy(entry.id, detail) },
    };
    // A retry no longer offered (a replayed failure, or a turn that wrote) still leaves the details to take along.
    const way = action === 'retry' && !canRetry ? ways.copyDetails : ways[action];
    return h('p', { class: 'entry entry-notice tone-error' }, icon('alert'), h('span', {}, entry.text),
      h('button', { type: 'button', class: 'notice-action', 'data-key': `failure:${entry.id}`, onclick: way.run },
        way.label));
  }

  private async copy(id: string, text: string): Promise<void> {
    if (!await writeClipboard(text)) return;
    clearTimeout(this.copiedTimer);
    this.copied = id;
    this.rerender();
    this.copiedTimer = setTimeout(() => {
      this.copied = undefined;
      this.rerender();
    }, COPIED_MS);
  }

  private welcome(canSuggest: boolean): HTMLElement {
    this.suggestions.forEach(button => {
      button.disabled = !canSuggest;
    });
    return this.welcomeNode;
  }
}

function thinkingHint({ hint, reasoningSince }: TranscriptState): HTMLElement | null {
  if (hint) return h('p', { class: 'thinking-hint' }, hint);
  if (reasoningSince === undefined) return null;
  const counter = h('span', {}, copy.seconds(Math.max(0, Math.round((Date.now() - reasoningSince) / 1000))));
  counter.dataset.start = String(reasoningSince);
  return h('p', { class: 'thinking-hint' }, `${copy.thinking} `, counter);
}

function sameSignature(a: unknown[], b: unknown[]): boolean {
  return a.length === b.length && a.every((value, index) => value === b[index]);
}

/**
 * The icons under a finished turn: copy its reply, and undo its changes while
 * offered. Undo asks in one line first when it would overwrite later changes.
 */
function turnActions(
  id: string, end: TurnEnd, undo: UndoState, copied: boolean,
  actions: Pick<TranscriptActions, 'undo' | 'cancelUndo'> & { copy: () => void },
): HTMLElement {
  const { changes } = end;
  if (changes !== undefined && undo.confirm === changes) {
    return h('div', { class: 'entry turn-actions', role: 'alert' },
      h('span', { class: 'undo-ask' }, copy.undoChanged),
      h('button', { type: 'button', class: 'undo-button', 'data-key': `undo:${changes}`, onclick: actions.cancelUndo }, copy.cancel),
      h('button', { type: 'button', class: 'undo-button', onclick: () => actions.undo(changes, true) }, copy.undoAnyway));
  }
  return h('div', { class: 'entry turn-actions' },
    end.reply ? actionButton(copied ? 'check' : 'copy', copied ? copy.copied : copy.copyReply, `copy:${id}`, actions.copy) : null,
    changes !== undefined && undo.offers.has(changes)
      ? actionButton('undo', copy.undo, `undo:${changes}`, () => actions.undo(changes)) : null);
}

function actionButton(name: IconName, label: string, key: string, onclick: () => void): HTMLButtonElement {
  return h('button', {
    type: 'button', class: 'icon-button action-button', 'aria-label': label, title: label, 'data-key': key, onclick,
  }, icon(name));
}

/** One transcript entry that is not a step. */
function entryNode(entry: Exclude<Entry, Step | { kind: 'changes' }>, streaming: boolean): HTMLElement {
  switch (entry.kind) {
    case 'user':
      return h('div', { class: 'entry entry-user' },
        entry.images ? h('div', { class: 'user-images' }, ...entry.images.map(({ filename, src }) => (src
          ? h('img', { class: 'user-image', src, alt: filename })
          : h('span', { class: 'chip', title: filename }, icon('image'), filename)))) : null,
        entry.files ? h('div', { class: 'user-images' }, ...entry.files.map(({ filename, size }) => h('span', {
          class: 'chip', title: filename }, icon('files'), filename, size === undefined ? '' : ` · ${copy.fileSize(size)}`)))
          : null,
        entry.text ? h('div', { class: 'bubble' }, entry.text) : null);
    case 'assistant':
      return h('div', { class: `entry entry-assistant${streaming ? ' is-streaming' : ''}` },
        h('div', { class: 'reply' }, ...renderMarkdown(entry.text)));
    case 'incoming':
      return h('section', { class: 'entry entry-incoming' },
        h('div', { class: 'incoming-head' }, icon('incoming'),
          h('span', { class: 'incoming-title' }, copy.incomingFrom(entry.sourceTitle || copy.otherConversation)),
          entry.status ? h('span', { class: 'chip' }, copy.messageStatus[entry.status] ?? entry.status) : null),
        h('div', { class: 'incoming-body' }, ...renderMarkdown(entry.text)));
    case 'notice':
      return h('p', { class: `entry entry-notice tone-${entry.tone}` },
        entry.tone === 'error' ? icon('alert') : null, h('span', {}, entry.text));
  }
}
