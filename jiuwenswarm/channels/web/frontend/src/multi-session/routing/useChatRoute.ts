import { useCallback, useEffect, useState } from 'react';
import { getWorkspaceContext, nativeWorkspaceIdentity } from '../../services/nativeWorkspaceStorage';
import { entityServiceId } from '../../services/serviceIdentity';
import { appRoutePath, chatRoutePath, parseChatRoute, type ChatRoute } from './route';

function markedState() {
  const workspaceRoute = getWorkspaceContext();
  return workspaceRoute ? { ...window.history.state, nativeWorkspace: nativeWorkspaceIdentity(workspaceRoute.owner) } : null;
}

function currentRoute(): ChatRoute {
  const pathname = window.location.pathname;
  return parseChatRoute(pathname) ?? { kind: 'not-found', pathname };
}

export function restoreWorkspaceRoute(): ChatRoute {
  const workspaceRoute = getWorkspaceContext();
  if (!workspaceRoute) return currentRoute();
  const { owner, defaultConnection } = workspaceRoute;
  const prior = window.history.state?.nativeWorkspace;
  const matching = prior === undefined || prior === nativeWorkspaceIdentity(owner);
  let route = currentRoute();
  let service: string | undefined;
  if (matching) {
    try {
      if (route.kind === 'chat-session') service = entityServiceId(route.sessionId);
      if (route.kind === 'chat-new') service = route.serviceId;
      if (route.kind === 'design-project') {
        service = entityServiceId(route.projectId);
        if (route.sessionId && entityServiceId(route.sessionId) !== service) service = '';
      }
    } catch { service = ''; }
  }
  if (!matching || (service !== undefined && !owner.services.some((s) => s.id === service))) {
    route = { kind: 'chat-new', serviceId: defaultConnection };
    window.history.replaceState(markedState(), '', chatRoutePath(route));
    return route;
  }
  if (prior === undefined) window.history.replaceState(markedState(), '');
  return route;
}

export function releaseWorkspaceRoute(): void {
  const state = { ...window.history.state };
  delete state.nativeWorkspace;
  window.history.replaceState(state, '', appRoutePath('/'));
}

export function useChatRoute() {
  const [route, setRoute] = useState<ChatRoute>(() => parseChatRoute(window.location.pathname) ?? { kind: 'chat-new' });
  useEffect(() => {
    const onPopState = () => setRoute(restoreWorkspaceRoute());
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);
  const navigate = useCallback((next: ChatRoute, options?: { replace?: boolean }) => {
    const method = options?.replace ? 'replaceState' : 'pushState';
    window.history[method](markedState(), '', chatRoutePath(next));
    setRoute(next);
  }, []);
  return { route, navigate };
}
