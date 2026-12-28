import { clsx } from 'clsx';

/** AntD mounts these popups outside the view. Preserve the plugin's classes on every region. */
export function withPopupScope<T extends { popup?: { root?: string } }>(classNames: T | undefined, scope?: string) {
  if (!scope) return classNames;
  return {
    ...classNames,
    popup: { ...classNames?.popup, root: clsx(classNames?.popup?.root, scope) },
  };
}
