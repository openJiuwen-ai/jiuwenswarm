/**
 * Web 面板定时任务启用配额：只拦「变成启用」。
 * 已在运行的任务改其他字段不占新名额；新建为暂停也不占。
 */
export function quotaBlocksEnable(
  nextEnabled: boolean,
  alreadyRunning: boolean,
  quotaFull: boolean,
): boolean {
  if (!nextEnabled || alreadyRunning) return false;
  return quotaFull;
}
