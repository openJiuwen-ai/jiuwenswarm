/** Match the Core homepage contract and remove transient sharing parameters. */
export function normalizeBilibiliProfile(value: string): string | null {
  try {
    const url = new URL(value.trim());
    const authority = /^https:\/\/([^/?#]+)/i.exec(value.trim())?.[1].toLowerCase();
    if (url.protocol !== 'https:' || authority !== 'space.bilibili.com' || url.username || url.password) return null;
    const match = /^\/([1-9][0-9]{0,19})(?:\/(?:upload\/video|upload\/article|dynamic))?\/?$/.exec(url.pathname);
    return match ? `https://space.bilibili.com/${match[1]}` : null;
  } catch {
    return null;
  }
}
