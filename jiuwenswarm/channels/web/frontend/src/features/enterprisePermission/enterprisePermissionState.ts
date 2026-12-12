/**
 * 企业版会话授权模式（默认权限 / 会话级全量授权）的前端纯逻辑。
 *
 * 与 React 状态和传输层解耦：响应解析与在途请求顺序守卫可以单独用 node --test 验证。
 */

export type EnterprisePermissionMode = 'default' | 'full_access';

/**
 * 解析 `permissions.session.authorization_mode.get` 的响应。
 *
 * 只有 `mode` 明确为 `default | full_access` 才视为"已知"；缺字段、非法值、非对象一律
 * 返回 null，由调用方进入"未知"态，而不是静默当作默认权限——后者会让选择器显示
 * "默认权限"而后端实际按完全授权执行。
 */
export function parseEnterprisePermissionMode(payload: unknown): EnterprisePermissionMode | null {
  if (payload === null || typeof payload !== 'object') return null;
  const mode = (payload as { mode?: unknown }).mode;
  return mode === 'default' || mode === 'full_access' ? mode : null;
}

/**
 * 新建会话页应展示 / 随后写入的授权档位：只用本地偏好，不用上一会话的服务端模式。
 *
 * 进入既有会话时 GET 会把内存态更新为服务端模式，但不会写回 localStorage。
 * 若新建会话误用内存态，从 ``full_access`` 既有会话点「新建」会静默继承完全授权；
 * 刷新页面后却又回到偏好，前后不一致。``previousServerMode`` 仅用于标明不得继承的来源。
 */
export function resolveEnterprisePermissionForNewConversation(
  localPreference: EnterprisePermissionMode,
  _previousServerMode?: EnterprisePermissionMode,
): EnterprisePermissionMode {
  return localPreference;
}

/**
 * 在途请求顺序守卫。
 *
 * 切换会话与设置模式都是异步请求：会话 A 的 GET 尚在途时用户已切到 B（或对当前会话
 * 发起 set），A 的响应晚到就会把 B 的状态覆盖掉，或把一次更新的 set 回滚。
 *
 * 用法：每发起一轮加载或设置前先 `invalidate()` 作废全部在途请求并取得票据；响应
 * 返回后用 `accept(ticket, sessionId, activeSessionId)` 判断是否仍可落到 UI——票据已被
 * 更新的一轮作废、或响应所属会话已不是当前会话，则丢弃该响应。
 */
export class EnterprisePermissionRequestGate {
  private epoch = 0;

  /** 作废全部在途请求，返回新一轮的票据。 */
  invalidate(): number {
    this.epoch += 1;
    return this.epoch;
  }

  /**
   * 票据是否仍属于最新一轮（之后没有再发起过加载或设置）。
   * 只需校验"未被更新的一轮作废"时使用，例如新建会话补写授权的失败回填——其目标
   * 会话尚未成为当前会话，不能做会话比对。
   */
  isCurrent(ticket: number): boolean {
    return ticket === this.epoch;
  }

  /** 响应是否可以落到当前会话的 UI：票据未被作废，且响应所属会话就是当前会话。 */
  accept(ticket: number, sessionId: string, activeSessionId: string | null | undefined): boolean {
    return this.isCurrent(ticket) && sessionId !== '' && sessionId === activeSessionId;
  }
}
