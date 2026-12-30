/**
 * GoalBar — 持续目标（Goal）吸附条
 *
 * 位置：ChatPanel 的 chat-compose 区域内，InteractionSlot（授权/交互卡）之后、
 * InputArea 之前。视觉上是紧贴输入框的吸附条（参照 InteractionSlot.css
 * `.interaction-slot--attached` / ChatPanel.css `.chat-active-team-group` 共用的公式：
 * `width: calc(100% - 48px); margin: 0 auto -1px;` + `border-radius: 18px 18px 0 0`），
 * 不是独立悬浮卡片。
 *
 * 只在存在 goal 时渲染（不管 goal 是通过 "+" 菜单 armed 流程、还是聊天里直接说明、还是
 * 后端自动识别设置的，只要 goalStore 里有数据就显示——armed 态本身不在这里处理，那是
 * InputArea 工具栏"目标"标签的职责，见 InputArea.tsx）。goal 清除时自动消失。
 *
 * 后端协议：一个 session 同时最多一个 Goal，见
 * cjh/goal/Goal持续目标Web前端对接.md。真机联调受限于后端未实现，见 progress.md 待办清单。
 */

import { useEffect, useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Pause, Pencil, Play, Target, Trash2 } from 'lucide-react';
import { useChatStore, useGoalStore, useSessionStore } from '../../stores';
import type { GoalExtension, GoalRecord, GoalStatus } from '../../types';
import { hasPendingGoalAction } from '../../features/goalMode/goalModeGate';
import { isTeamAgentMode } from '../../features/planMode/wireMode';
import { EditGoalModal } from './EditGoalModal';
import './GoalBar.css';

interface GoalBarProps {
  onSetGoal: (sessionId: string, objective: string) => void;
  onPauseGoal: (sessionId: string) => void;
  onResumeGoal: (sessionId: string, extension?: GoalExtension) => void;
  onClearGoal: (sessionId: string) => void;
}

/** disconnected/unknown 是纯前端展示态，跟后端 goal.status 无关，见真实环境联调方案。 */
type DisplayTone = 'active' | 'paused' | 'completed' | 'blocked' | 'disconnected' | 'unknown';

const STATUS_TONE: Record<string, DisplayTone> = {
  active: 'active',
  paused: 'paused',
  completed: 'completed',
  blocked: 'blocked',
};

function formatSeconds(totalSeconds: number): string {
  const seconds = Math.max(0, Math.floor(totalSeconds));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const remainSeconds = seconds % 60;
  return remainSeconds > 0 ? `${minutes}m ${remainSeconds}s` : `${minutes}m`;
}

// 旧口径兜底：后端没下发 time_used_seconds 时，退回"创建到现在"的总时长近似
// （created_at 后端不下发，实际几乎总是走 localCreatedAt，见 goalStore.ts 里的说明）。
function formatElapsedFallback(createdAtIso: string | undefined, now: number): string {
  if (!createdAtIso) return '0s';
  const startMs = new Date(createdAtIso).getTime();
  return formatSeconds((now - startMs) / 1000);
}

// 新口径：time_used_seconds 是后端已结算的累计耗时，active_started_at 是当前 active 计时段
// 的起点；只有 active 时才叠加"从 active_started_at 到浏览器当前时间"这段实时增量。
// 见 Goal持续目标Web前端对接4.md「前端耗时展示对接」。
function formatElapsedFromGoal(goal: GoalRecord, now: number): string {
  const base = goal.time_used_seconds ?? 0;
  if (goal.status !== 'active' || !goal.active_started_at) return formatSeconds(base);
  const activeStartMs = Date.parse(goal.active_started_at);
  const activeElapsed = Number.isNaN(activeStartMs) ? 0 : Math.max(0, Math.floor((now - activeStartMs) / 1000));
  return formatSeconds(base + activeElapsed);
}

export function GoalBar({ onSetGoal, onPauseGoal, onResumeGoal, onClearGoal }: GoalBarProps) {
  const { t } = useTranslation();
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const goal = useGoalStore((s) => s.runtimes[activeSessionId ?? '']?.goal ?? null);
  const pendingAction = useGoalStore((s) => s.runtimes[activeSessionId ?? '']?.pendingAction ?? null);
  const queryStatus = useGoalStore((s) => s.runtimes[activeSessionId ?? '']?.queryStatus ?? 'ok');
  // 前后端连接是否正常，复用 webClient 原生 WS 状态机的镜像（不是心跳消息判断，见真实环境
  // 联调方案）——跟专门播报 agent 心跳的 connection.heartbeat 是两回事。
  const isConnected = useSessionStore((s) => s.isConnected);
  const isTeam = useSessionStore((s) => isTeamAgentMode(s.getRuntime(activeSessionId ?? '')?.mode));
  // 后端不下发 created_at（backend-requests.md #2），优先用真实值，没有时退回本地兜底时间
  const localCreatedAt = useGoalStore((s) => (goal ? s.localCreatedAt[goal.goal_id] : undefined));
  // completed 目标的 GoalBar 显隐单独用这个标记控制，不再靠 goal 是否存在于 store 里判断——
  // goal 数据本身要一直保留（"设为目标"徽章等消费方依赖 goal.objective），见 useWebSocket.ts
  // 的 applyIncomingGoal 注释。
  const bannerHidden = useGoalStore((s) => (goal ? Boolean(s.bannerHiddenGoalIds[goal.goal_id]) : false));
  const [editing, setEditing] = useState(false);
  const [extending, setExtending] = useState<{ sessionId: string; goalId: string; revision: number } | null>(null);
  const [additionalAttempts, setAdditionalAttempts] = useState('');
  const [expandedLimit, setExpandedLimit] = useState<string | null>(null);
  const limitDetailsId = useId();
  const [now, setNow] = useState(() => Date.now());
  // 暂停/恢复点击后的乐观图标翻转：只影响图标选哪个，不影响按钮是否可点（仍然沿用下面的
  // isDisabled 置灰）、也不影响状态文字颜色（那个继续等权威数据）。pendingAction
  // 落地（不管成功还是失败兜底完）后清空，让真实 goal.status 接管。
  const [optimisticPausable, setOptimisticPausable] = useState<boolean | null>(null);

  useEffect(() => {
    // 不管有没有后端计时字段，只有 active 才跳字——paused/blocked/completed 一律冻结在当前
    // 展示值上，不再继续走（就算是没有 time_used_seconds 兜底走旧口径的场景，也不该在非
    // active 期间继续累加）。
    if (!goal || goal.status !== 'active') return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [goal]);

  useEffect(() => {
    if (pendingAction === null) setOptimisticPausable(null);
  }, [pendingAction]);

  // 编辑弹窗打开期间目标在后台跑完了（用户可能没注意到，弹窗内容也不会自动同步最新状态）——
  // 与其等自动隐藏把弹窗连带 GoalBar 一起悄悄拽没（那样用户完全不知道发生了什么，编辑内容
  // 也白写了），不如一发现就主动关掉并提示，避免用户点保存把一个已经结束的目标悄悄"复活"。
  useEffect(() => {
    if (editing && goal?.status === 'completed' && activeSessionId) {
      setEditing(false);
      useChatStore.getState().addMessage(activeSessionId, {
        id: `error-${Date.now()}`,
        role: 'system',
        content: t('goal.editStaleWarning'),
        timestamp: new Date().toISOString(),
      });
    }
  }, [editing, goal?.status, activeSessionId, t]);

  // 没有目标（goal 为 null）时严格"不用管"——即使当前处于断联/查询失败，也不展示任何占位条；
  // 只有"这个会话之前已经查到过目标"（goal 非空，数据在断联/查询失败期间原样保留，不会被清空）
  // 才叠加 disconnected/unknown 展示态。goal 是否非空天然承担了这个判断，不需要额外的标记位。
  if (!activeSessionId || !goal) return null;
  if (goal.status === 'completed' && bannerHidden) return null;

  // completed 是终态，不需要叠加断联/未知态（已完成的目标不再自动更新，见真实环境联调方案 9a）。
  const degraded: 'disconnected' | 'unknown' | null =
    goal.status === 'completed'
      ? null
      : !isConnected
        ? 'disconnected'
        : queryStatus === 'unknown'
          ? 'unknown'
          : null;

  const attemptLimitReached = isTeam && goal.status === 'blocked' && goal.last_stop_reason === 'attempt_limit_exhausted';
  const tone: DisplayTone = degraded ?? STATUS_TONE[goal.status as GoalStatus] ?? 'active';
  const isPausable = goal.status === 'active';
  const isResumable = goal.status === 'paused' || goal.status === 'blocked';
  const limitKey = JSON.stringify([activeSessionId, goal.goal_id, goal.revision]);
  const limitExpanded = expandedLimit === limitKey;
  const nextStep = goal.last_assessment?.next_instruction?.trim();
  const stepCharacters = Array.from(nextStep?.replace(/\s+/g, ' ') ?? '');
  const nextStepPreview = stepCharacters.length > 100 ? `${stepCharacters.slice(0, 100).join('')}…` : stepCharacters.join('');
  const remainingWork = goal.last_assessment?.remaining_work?.trim();
  const elapsed = goal.time_used_seconds !== undefined
    ? formatElapsedFromGoal(goal, now)
    : formatElapsedFallback(goal.created_at ?? localCreatedAt, now);
  const showExtension = attemptLimitReached && extending?.sessionId === activeSessionId
    && extending.goalId === goal.goal_id && extending.revision === goal.revision;
  const attempts = Number(additionalAttempts);
  const validAttempts = Number.isSafeInteger(attempts) && attempts > 0;
  // bugfix 2026092201 bug001 第9轮修订（第7轮的方向反了，这里改回来）：GoalBar 的编辑/
  // 暂停(恢复)/删除三个按钮统一只用 hasPendingGoalAction 做"上一次操作还没回执"的双击
  // 防护，都不受 isGoalStatusActive 限制——这也是 bugfix 之前的原始语义。
  //
  // 用户明确澄清过："+"菜单目标开关的关闭方向、目标 tag 的 × 关闭按钮是"轻量切换/随手一点"
  // 的入口，active 时要挡，防止手滑关掉正在执行的目标；但 GoalBar 的"删除"按钮是用户专门
  // 打开这个悬浮条、有意识点击的正式终止入口，语义是"我现在就要终止并删除这个正在执行的
  // 目标"，不该被同一套"active 就算忙"的判断锁死——锁死了用户就没有任何正式渠道能主动
  // 停掉一个正在跑偏的目标（"暂停"只是暂停，不是终止/清除）。第7轮把删除和"+"菜单/tag
  // 归成一类、只把编辑和暂停摘出来，分类分错了，这次把删除也一起摘出来。
  const isDisabled = hasPendingGoalAction(activeSessionId) || degraded !== null;
  // 图标显示用的"是否展示为可暂停"：乐观值优先，否则用真实状态。
  const displayAsPausable = optimisticPausable ?? isPausable;

  return (
    <div className="goal-bar-attached" data-testid="goal-bar-attached">
      <div
        className={`goal-bar goal-bar--tone-${tone}${attemptLimitReached ? ' goal-bar--attempt-limit' : ''}`}
        data-testid="goal-bar"
        data-variant={tone}
      >
        <div className="goal-bar__main" data-testid="goal-bar-main">
          <span className="goal-bar__status-group" data-testid="goal-bar-status-group">
            <Target size={16} strokeWidth={2} className="goal-bar__icon" data-testid="goal-bar-icon" />
            <span className={`goal-bar__status goal-bar__status--${tone}`} data-testid="goal-bar-status" data-variant={tone}>
              {attemptLimitReached && !degraded
                ? t('goal.attemptLimitReached', { used: goal.attempt_count, limit: goal.effective_max_attempts })
                : t(`goal.status.${degraded ?? goal.status}`, degraded ?? goal.status)}
            </span>
          </span>
          {attemptLimitReached ? (
            nextStep && (
              <span className="goal-bar__next-step" data-testid="goal-bar-next-step">
                {t('goal.limitDetails.nextStep', { step: nextStepPreview })}
              </span>
            )
          ) : (
            <>
              <span className="goal-bar__objective" title={goal.objective} data-testid="goal-bar-objective">
                {goal.objective}
              </span>
              <span className="goal-bar__elapsed" data-testid="goal-bar-elapsed">
                · {elapsed}
              </span>
            </>
          )}
        </div>
        <div className="goal-bar__actions" data-testid="goal-bar-actions">
          {attemptLimitReached && (
            <button
              type="button"
              className="goal-bar__details-button"
              aria-expanded={limitExpanded}
              aria-controls={limitDetailsId}
              onClick={() => setExpandedLimit(limitExpanded ? null : limitKey)}
              data-testid="goal-bar-limit-details-toggle"
            >
              {t(limitExpanded ? 'goal.limitDetails.hide' : 'goal.limitDetails.show')}
            </button>
          )}
          {!isTeam && goal.status !== 'completed' && (
            <button
              type="button"
              title={t('goal.action.editTooltip')}
              className="goal-bar__action-btn"
              disabled={isDisabled}
              onClick={() => setEditing(true)}
              data-testid="goal-bar-edit-button"
            >
              <Pencil size={14} strokeWidth={2} />
            </button>
          )}
          {attemptLimitReached && !showExtension ? (
            <button
              type="button"
              className="goal-bar__extension-button"
              data-testid="goal-bar-extend-button"
              disabled={isDisabled}
              onClick={() => {
                setAdditionalAttempts('');
                setExtending({ sessionId: activeSessionId, goalId: goal.goal_id, revision: goal.revision });
              }}
            >
              {t('goal.action.extend')}
            </button>
          ) : !isTeam && (isPausable || isResumable) && (
            <button
              type="button"
              title={displayAsPausable ? t('goal.action.pauseTooltip') : t('goal.action.resumeTooltip')}
              className="goal-bar__action-btn"
              disabled={isDisabled}
              onClick={() => {
                if (isPausable) {
                  setOptimisticPausable(false);
                  onPauseGoal(activeSessionId);
                } else {
                  setOptimisticPausable(true);
                  onResumeGoal(activeSessionId);
                }
              }}
              data-testid="goal-bar-pause-resume-button"
              data-variant={displayAsPausable ? 'pause' : 'resume'}
            >
              {displayAsPausable ? <Pause size={14} strokeWidth={2} /> : <Play size={14} strokeWidth={2} />}
            </button>
          )}
          {!isTeam && (
            <button
              type="button"
              title={t('goal.action.deleteTooltip')}
              className="goal-bar__action-btn goal-bar__action-btn--danger"
              disabled={isDisabled}
              onClick={() => onClearGoal(activeSessionId)}
              data-testid="goal-bar-delete-button"
            >
              <Trash2 size={14} strokeWidth={2} />
            </button>
          )}
          {showExtension && extending && (
            <form
              className="goal-bar__extension"
              data-testid="goal-bar-extension-form"
              onSubmit={(event) => {
                event.preventDefault();
                if (!validAttempts || isDisabled) return;
                setExtending(null);
                onResumeGoal(extending.sessionId, {
                  goalId: extending.goalId,
                  expectedRevision: extending.revision,
                  additionalAttempts: attempts,
                });
              }}
            >
              <label>
                <span>{t('goal.action.additionalAttempts')}</span>
                <input
                  type="number"
                  min={1}
                  step={1}
                  required
                  value={additionalAttempts}
                  onChange={(event) => setAdditionalAttempts(event.target.value)}
                />
              </label>
              <button type="submit" className="goal-bar__extension-button" disabled={!validAttempts || isDisabled}>
                {t('goal.action.confirmExtend')}
              </button>
              <button type="button" className="goal-bar__extension-button" onClick={() => setExtending(null)}>
                {t('goal.action.cancelExtend')}
              </button>
            </form>
          )}
        </div>
      </div>

      {attemptLimitReached && (
        <dl
          id={limitDetailsId}
          className="goal-bar__limit-details"
          hidden={!limitExpanded}
          data-testid="goal-bar-limit-details"
        >
          <dt>{t('goal.limitDetails.objective')}</dt>
          <dd data-testid="goal-bar-objective">{goal.objective}</dd>
          <dt>{t('goal.limitDetails.elapsed')}</dt>
          <dd data-testid="goal-bar-elapsed">{elapsed}</dd>
          {remainingWork && (
            <>
              <dt>{t('goal.limitDetails.remainingWork')}</dt>
              <dd data-testid="goal-bar-remaining-work">{remainingWork}</dd>
            </>
          )}
          {nextStep && (
            <>
              <dt>{t('goal.limitDetails.nextStepLabel')}</dt>
              <dd data-testid="goal-bar-full-next-step">{nextStep}</dd>
            </>
          )}
        </dl>
      )}

      {editing && (
        <div data-testid="goal-bar-edit-modal-slot">
          <EditGoalModal
            initialObjective={goal.objective}
            onCancel={() => setEditing(false)}
            onSave={(objective) => {
              // 防御性兜底：正常情况下上面那个 useEffect 会在目标转 completed 的瞬间就关掉弹窗，
              // 这里理论上不会命中，但保存动作本身是不可逆的（会把已完成的目标复活），多一层检查
              // 成本很低。
              const latestGoal = useGoalStore.getState().runtimes[activeSessionId]?.goal;
              if (!latestGoal || latestGoal.goal_id !== goal.goal_id || latestGoal.status === 'completed') {
                setEditing(false);
                useChatStore.getState().addMessage(activeSessionId, {
                  id: `error-${Date.now()}`,
                  role: 'system',
                  content: t('goal.editStaleWarning'),
                  timestamp: new Date().toISOString(),
                });
                return;
              }
              onSetGoal(activeSessionId, objective);
              setEditing(false);
            }}
          />
        </div>
      )}
    </div>
  );
}
