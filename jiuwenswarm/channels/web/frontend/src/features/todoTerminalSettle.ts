/**
 * 轮次终态 todo 收敛的统一守卫入口。
 *
 * 仅当「本轮确实结束且不可续跑」时才结算运行中 todo（in_progress → cancelled）。
 * 暂停契约（pause 不改任务 status，便于续跑，见 interrupt_result pause 分支注释）：
 * - isPaused：会话处于暂停态；
 * - pauseGuard：用户发起 pause 到 ack 之间的本地窗口标记（useWebSocket 的
 *   pauseSettleGuardRef，覆盖 processing_status(false) / chat.error 帧先于
 *   pause ack 到达、isPaused 尚未置位的时序缺口）。
 * 任一命中即不结算，避免可续跑任务被提前写成 cancelled。另豁免：历史加载中、
 * 团队模式（任务板由 progress_frozen / freezeTeamExecutionPresentation 机制
 * 负责冻结展示）、Goal 续跑中（可能只是问答子轮失败）。
 * processing_status(false) / chat.error（普通复位与转发流死亡）/ 心跳收口 /
 * resume 确认无活跃任务，各终态接入点必须共用此口径。
 */

import { useChatStore } from '../stores/chatStore';
import { useGoalStore } from '../stores/goalStore';
import { useSessionStore } from '../stores/sessionStore';
import { useTodoStore } from '../stores/todoStore';

export function settleTodosIfTurnEnded(sessionId: string, pauseGuard?: Set<string>): void {
  const runtime = useChatStore.getState().getRuntime(sessionId);
  if (runtime?.isPaused || runtime?.isLoadingHistory) return;
  if (pauseGuard?.has(sessionId)) return;
  if (useSessionStore.getState().getRuntime(sessionId)?.mode === 'team') return;
  if (useGoalStore.getState().runtimes[sessionId]?.goal?.status === 'active') return;
  useTodoStore.getState().settleRunningTodos(sessionId);
}
