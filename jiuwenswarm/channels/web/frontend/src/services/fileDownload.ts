import { userPlaneFetch } from './userPlaneAccess';

/**
 * The GET stays a native link and keeps depending on the login cookie; the
 * HEAD probe runs through the user-plane credential channel so a 401 rotates
 * the session once and rewrites the cookie before the navigation fires.
 */
export function fileDownloadHead(url: string): Promise<Response> {
  return userPlaneFetch(url, { method: 'HEAD' });
}

/** A transient HEAD failure must not prevent an independently authorized GET. */
export async function prepareFileDownload(url: string): Promise<boolean> {
  try {
    const response = await fileDownloadHead(url);
    return response.ok || response.status >= 500 || response.status === 405;
  } catch {
    return true;
  }
}
