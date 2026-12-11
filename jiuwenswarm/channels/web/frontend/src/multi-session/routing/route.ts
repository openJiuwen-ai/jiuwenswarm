import { serviceIdPattern } from '../../services/serviceIdentity';

export type ChatRoute =
  | { kind: 'chat-new'; serviceId?: string }
  | { kind: 'group-chat'; groupId?: string }
  | { kind: 'chat-session'; sessionId: string }
  | { kind: 'design-project'; projectId: string; sessionId?: string }
  | { kind: 'not-found'; pathname: string };

function basePath(): string {
  const base = (import.meta.env.BASE_URL || '/').replace(/\/+$/, '');
  return base === '.' || base === '/' ? '' : base;
}

function withBasePath(pathname: string): string {
  return `${basePath()}${pathname}`;
}

export function appRoutePath(pathname: string): string {
  return withBasePath(pathname.startsWith('/') ? pathname : `/${pathname}`);
}

export function parseChatRoute(pathname: string): ChatRoute | null {
  const base = basePath();
  if (base && pathname !== base && !pathname.startsWith(`${base}/`)) return null;
  const appPath = base ? pathname.slice(base.length) || '/' : pathname;
  const path = appPath.length > 1 ? appPath.replace(/\/+$/, '') : appPath;
  if (path === '/chat/new') return { kind: 'chat-new', serviceId: 'local' };
  if (path === '/' || path === '/chat') return { kind: 'chat-new' };
  const draft = path.match(/^\/chat\/new\/([^/]+)$/);
  if (draft && draft[1] !== 'local' && serviceIdPattern.test(draft[1])) return { kind: 'chat-new', serviceId: draft[1] };
  if (path === '/groups') return { kind: 'group-chat' };
  const groupMatch = path.match(/^\/groups\/([^/]+)$/);
  if (groupMatch) return { kind: 'group-chat', groupId: decodeURIComponent(groupMatch[1]) };
  if (path === '/system-plugin-recovery') return { kind: 'chat-new' };
  const designSessionMatch = path.match(/^\/design\/([^/]+)\/([^/]+)$/);
  if (designSessionMatch) {
    return {
      kind: 'design-project',
      projectId: decodeURIComponent(designSessionMatch[1]),
      sessionId: decodeURIComponent(designSessionMatch[2]),
    };
  }
  const designMatch = path.match(/^\/design\/([^/]+)$/);
  if (designMatch) {
    return { kind: 'design-project', projectId: decodeURIComponent(designMatch[1]) };
  }
  const match = path.match(/^\/chat\/([^/]+)$/);
  if (!match) return null;
  const sessionId = decodeURIComponent(match[1]);
  return { kind: 'chat-session', sessionId };
}

export function chatRoutePath(route: ChatRoute): string {
  if (route.kind === 'chat-new') return withBasePath(route.serviceId && route.serviceId !== 'local' ? `/chat/new/${route.serviceId}` : '/chat/new');
  if (route.kind === 'chat-session') return withBasePath(`/chat/${encodeURIComponent(route.sessionId)}`);
  if (route.kind === 'group-chat') return withBasePath(route.groupId ? `/groups/${encodeURIComponent(route.groupId)}` : '/groups');
  if (route.kind === 'design-project') {
    const projectPath = `/design/${encodeURIComponent(route.projectId)}`;
    return route.sessionId
      ? withBasePath(`${projectPath}/${encodeURIComponent(route.sessionId)}`)
      : withBasePath(projectPath);
  }
  return route.pathname;
}
