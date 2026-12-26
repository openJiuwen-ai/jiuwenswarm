import type { AgentMode, Permission } from '../types';

const NON_AGENT_PERMISSION_OPTIONS: Permission[] = ['default', 'full_access'];
const AGENT_PERMISSION_OPTIONS: Permission[] = ['default', 'automatic', 'full_access'];

// The HTTP client has no routes for session.permission.get or session.permission.set.
export function supportsSessionPermissionControl(enterprise: boolean, transport: string): boolean {
  return !enterprise && transport === 'websocket';
}

export function permissionOptionsForMode(mode: AgentMode, teamSmartSupported = false): Permission[] {
  return mode === 'agent' || (mode === 'team' && teamSmartSupported)
    ? AGENT_PERMISSION_OPTIONS
    : NON_AGENT_PERMISSION_OPTIONS;
}

export function effectivePermissionProfile(
  persistedProfile: Permission,
  mode: AgentMode,
  teamSmartSupported = false,
): Permission {
  if (persistedProfile === 'automatic' && mode !== 'agent' && !(mode === 'team' && teamSmartSupported)) return 'default';
  return persistedProfile;
}

/** Resolve the Web config facade using the permission boundary as the authority. */
export function resolveComposerPermissionProfile(config?: Readonly<Record<string, unknown>> | null): Permission {
  const enabled = config?.permissions_enabled;
  if (enabled === false || enabled === 'false') return 'full_access';
  if (enabled === true || enabled === 'true') {
    return config?.permissions_profile === 'automatic' ? 'automatic' : 'default';
  }
  return config?.permissions_profile === 'full_access' ? 'full_access' : 'default';
}

const TEAM_PERMISSION_SELECTION_KEY = 'jiuwenswarm.teamPermissionSelection.';

/** An initial WebUI preference, used only for displaying the read-only picker. */
export function getTeamPermissionSelection(sessionId: string): Permission | null {
  try {
    const stored = window.localStorage.getItem(TEAM_PERMISSION_SELECTION_KEY + sessionId);
    if (stored === 'default' || stored === 'automatic' || stored === 'full_access') return stored;
  } catch {
    // Browsers can block storage in private or embedded contexts.
  }
  return null;
}

export function rememberTeamPermissionSelection(sessionId: string, profile: Permission): void {
  try {
    if (!getTeamPermissionSelection(sessionId)) {
      window.localStorage.setItem(TEAM_PERMISSION_SELECTION_KEY + sessionId, profile);
    }
  } catch {
    // The stored preference is display-only.
  }
}
