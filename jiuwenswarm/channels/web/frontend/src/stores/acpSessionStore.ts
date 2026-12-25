import { create } from 'zustand';
import { parseConfigBoolean } from '../features/settings/services/settingsContract';
import { webRequest } from '../services/webClient';
import type { Session } from '../types';

/** One page of ACP sessions. */
export const ACP_SESSION_PAGE_SIZE = 50;
/** session.list clamps larger limits to this. */
export const ACP_SESSION_LIMIT_MAX = 200;

const ACP_VIEW_KEY = 'jiuwenswarm_sidebar_acp_view';

interface SessionListResponse {
  sessions?: Session[];
  total?: number;
}

/**
 * The gateway answers an ACP client's first prompt on a new session id and
 * leaves the session/new session behind with no messages; listing those
 * shells would show an empty twin of every ACP conversation.
 */
export function visibleAcpSessions(sessions: Session[]): Session[] {
  return sessions.filter((session) => (session.message_count ?? 0) > 0);
}

function loadAcpView(): boolean {
  try {
    return localStorage.getItem(ACP_VIEW_KEY) === '1';
  } catch {
    return false;
  }
}

function saveAcpView(active: boolean): void {
  try {
    if (active) localStorage.setItem(ACP_VIEW_KEY, '1');
    else localStorage.removeItem(ACP_VIEW_KEY);
  } catch {
    // Storage may be unavailable (private mode); the view then lasts for this page only.
  }
}

interface AcpSessionState {
  enabled: boolean;
  /** The sidebar lists ACP sessions instead of the current work mode's projects. */
  active: boolean;
  sessions: Session[];
  /** Sessions the backend holds for the acp channel, empty shells included. */
  total: number;
  /** How many sessions the backend has been asked for so far. */
  requested: number;
  loading: boolean;
  error: string | null;
  setActive: (active: boolean) => void;
  setEnabled: (value: unknown) => void;
  load: (limit?: number) => Promise<void>;
  loadMore: () => Promise<void>;
}

let acpSessionsRequestId = 0;

export const useAcpSessionStore = create<AcpSessionState>((set, get) => ({
  enabled: false,
  active: loadAcpView(),
  sessions: [],
  total: 0,
  requested: 0,
  loading: false,
  error: null,

  setActive: (active) => {
    saveAcpView(active);
    set({ active });
  },

  setEnabled: (value) => set({ enabled: parseConfigBoolean(value) }),

  load: async (limit) => {
    const requested = Math.min(
      limit ?? Math.max(get().requested, ACP_SESSION_PAGE_SIZE),
      ACP_SESSION_LIMIT_MAX,
    );
    const requestId = ++acpSessionsRequestId;
    set({ loading: true, error: null });
    try {
      const payload = await webRequest<SessionListResponse>('session.list', {
        channel: 'acp',
        limit: requested,
        offset: 0,
      });
      if (requestId !== acpSessionsRequestId) return;
      set({
        sessions: visibleAcpSessions(payload.sessions || []),
        total: payload.total ?? 0,
        requested,
        loading: false,
      });
    } catch (error) {
      if (requestId !== acpSessionsRequestId) return;
      set({ loading: false, error: error instanceof Error ? error.message : String(error) });
    }
  },

  loadMore: async () => {
    await get().load(get().requested + ACP_SESSION_PAGE_SIZE);
  },
}));
