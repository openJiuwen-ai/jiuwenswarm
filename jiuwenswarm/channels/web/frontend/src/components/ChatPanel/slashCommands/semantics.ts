/**
 * 个人版 Team 会话不提供 Web 内置斜杠指令；企业版 Team 与普通会话共用同一份
 * 命令目录，是否可用由目录勾选决定。单 Agent 支持完整内置指令集。
 */
export function supportsWebSlashCommands(mode: string, enterprise = false): boolean {
  return mode !== 'team' || enterprise;
}

function isSlashCommandSupportedInMode(name: string, mode: string): boolean {
  return mode !== 'ptc' || !['plan', 'goal'].includes(name.toLowerCase());
}

/** 统一给快捷面板做模式过滤。 */
export function getWebSlashCommandsForMode<T extends { name: string }>(
  commands: T[],
  mode: string,
  enterprise = false,
): T[] {
  if (!supportsWebSlashCommands(mode, enterprise)) return [];
  return mode === 'ptc' ? commands.filter((command) => isSlashCommandSupportedInMode(command.name, mode)) : commands;
}

/** 菜单和执行入口共用：命令默认需要真实会话，显式声明 false 才允许在欢迎页使用。 */
export function canUseSlashCommand(
  command: { requiresSession?: boolean } | undefined,
  hasRealSession: boolean,
): boolean {
  return command != null && (command.requiresSession === false || hasRealSession);
}

/** 命令说明由后端维护；旧服务端或缺少当前语言时回退到原 description。 */
export function resolveSlashCommandDescription(
  command: { description: string; description_i18n?: Record<string, string> },
  language: string,
): string {
  const locale = language.trim().toLowerCase().replace(/_/g, '-');
  const descriptions = command.description_i18n;
  return descriptions?.[locale] || descriptions?.[locale.split('-')[0]] || command.description;
}

type GoalWithStatus = { status: string };

/** Plan 与 Goal 的共同互斥判定：只有已完成目标不阻止进入 Plan。 */
export function hasUnfinishedGoal(goal: GoalWithStatus | null | undefined): boolean {
  return goal != null && goal.status !== 'completed';
}

export type PlanGoalInterlockDecision = 'allow' | 'clear_goal_armed' | 'block';

/**
 * 进入 Plan 前处理 Goal：真实未完成目标必须阻止；仅选中但未提交的 Goal 开关可被 Plan 顶掉。
 */
export function resolvePlanGoalInterlock(
  goal: GoalWithStatus | null | undefined,
  goalArmed: boolean,
): PlanGoalInterlockDecision {
  if (hasUnfinishedGoal(goal)) return 'block';
  return goalArmed ? 'clear_goal_armed' : 'allow';
}

/** 未完成 Goal 存在时，指令选择器里的 `/plan` 必须呈禁用态。 */
export function isSlashCommandDisabledByGoal(name: string, unfinishedGoal: boolean): boolean {
  return unfinishedGoal && name.toLowerCase() === 'plan';
}

/**
 * 命令目录返回的已勾选参数：
 * undefined 表示不受参数管控（个人版 / 旧服务端）；空数组表示不允许任何参数；
 * 非空时输入的首个词必须是已勾选参数，否则按普通文本发送。
 */
export function isSlashCommandArgsAllowed(args: string, allowedArgs: string[] | undefined): boolean {
  if (allowedArgs === undefined) return true;
  const trimmed = args.trim();
  if (allowedArgs.length === 0) return trimmed.length === 0;
  const firstToken = trimmed.split(/\s+/)[0]?.toLowerCase() ?? '';
  return allowedArgs.some((allowed) => allowed.toLowerCase() === firstToken);
}

export interface SlashCommandExecutionOptions {
  /** 企业版 Team 开放已勾选命令；个人版 Team 仍全部关闭。 */
  enterprise?: boolean;
  /** 命令目录里该命令的已勾选参数；null 表示命令未勾选（企业版按普通文本发送）。 */
  allowedArgs?: string[] | null;
}

/**
 * `/fork` 和 `/plan` 是输入面板上的即时操作。只有独立命令才执行；
 * 带有其他文本时（如 `/fork title`）应保留原文并按普通消息发送。
 * 企业版下未勾选的命令或参数同样不执行，按普通文本发送。
 *
 * 调用方已先确认 name 存在于命令注册表中。
 */
export function shouldExecuteRegisteredSlashCommand(
  name: string,
  args: string,
  mode: string,
  options: SlashCommandExecutionOptions = {},
): boolean {
  const normalizedName = name.toLowerCase();
  if (!supportsWebSlashCommands(mode, options.enterprise ?? false)) return false;
  if (!isSlashCommandSupportedInMode(normalizedName, mode)) return false;
  if (options.allowedArgs === null) return false;
  if (!isSlashCommandArgsAllowed(args, options.allowedArgs ?? undefined)) return false;
  return !['fork', 'plan'].includes(normalizedName) || args.trim().length === 0;
}
