import type { AgentMode, Permission } from '../types';

const NON_AGENT_PERMISSION_OPTIONS: Permission[] = ['default', 'full_access'];
const AGENT_PERMISSION_OPTIONS: Permission[] = ['default', 'automatic', 'full_access'];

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
