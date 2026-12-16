export const DEFAULT_RESULT_SPEECH = '请查看任务卡片中的最新结果。';
import { readableError } from '../duplexErrorDetail';
/** Model instructions for voice task control; user and result data retain their language. */
import type { RealtimeBrief } from './types.js';
import { announceLanguageInstruction, normalizeReplyLanguage } from './replyLanguage.js';

export const TASK_RESULT_SCOPE_INSTRUCTIONS =
  'Task status describes this Core Agent invocation, not the current state of the objects or background workflows it may have created. Only the receipt job_id identifies the Core invocation. IDs inside summary or result text identify external resources and must never substitute for job_id; include resource IDs in the instruction sent to Core. Send task changes and progress questions to jiuwen_queue_manage; Jiuwen resolves task identity, current state and revisions. Completion does not prohibit Core from later modifying or deleting the resulting resources. A completed invocation may report pending work, partial success or a blocked action. Preserve those outcomes from the result summary. Missing files do not prove a background workflow stopped; they also do not prove files will arrive later. Only report confirmed artifact availability and do not promise automatic follow-up without a confirmed notification mechanism.';

export const TASK_STATE_ANNOUNCEMENT_INSTRUCTIONS =
  'For each task, compare this receipt with what you already told the user in this conversation. Announce the newly confirmed state or result, not another version of the same promise. Use the task display title when supplied. Distinguish acceptance (request received), queued (waiting to run), running (execution started), waiting_user (blocked on the specific question or approval), cancelling (stop requested, execution not yet confirmed stopped), cancelled (execution confirmed stopped), and completed or failed (report the actual outcome). Never infer a transition from elapsed time, notification arrival or your earlier promise. An answer submitted is not an answer applied, and neither proves execution resumed. Say execution resumed only when the receipt confirms it. If there is no new fact and the user did not ask again, do not repeat an acknowledgement, the task requirements, or a promise to notify. If a response is required, briefly state that the previously confirmed state is unchanged; do not portray it as a new transition. A fresh user status question still needs a fresh query. For a real transition use a short factual update, for example 已接收，等待执行 / 已开始执行 / 正在等待你的回答 / 正在停止，尚未确认停止 / 已停止. These are state examples, not a fixed script. Preserve configured reply language.';

// Voice may answer approval cards; the rules keep consent explicit and unambiguous.
export const VOICE_APPROVAL_RULES =
  'Permission requests (permission_interrupt) require a manual click on the on-screen card, including refusal and remembered permissions. Never answer them through voice tools. Execution confirmation cards (confirm_interrupt) are the only voice approval cards. Approval cards (approval_cards) are answered by voice with jiuwen_task_answer, with answers only, using the exact option label from the card; Jiuwen binds and validates the single pending card. While a card is pending: if the user clearly says 同意, 允许, 可以 or 批准, answer with the card allow_answer; if the user clearly says 拒绝, 不要 or 取消这个操作, answer with its reject_answer (equally clear wording in another language counts). Voice offers allow_answer, reject_answer, session_answer and permanent_answer. Choose the session option (e.g. 会话内记住) only when the user says 本会话保持同意, 本会话同意, 这个会话都允许 or similar; it stops asking for the rest of this conversation. Choose the permanent option (permanent_answer, e.g. 永久记住) only when the user explicitly says 永久同意, 永久允许 or 以后都允许. If the meaning is unclear, or it is not clear that the user is answering the card, ask one short question and do not submit. If several cards are pending, ask the user to use the on-screen card; do not submit. A new request such as 打开微信 is a new task: delegate it normally; it waits in the queue until the approval is handled. Never use a new request as an answer to a card. The same rule applies to execution confirmation cards from typed chat. Do not query or construct card IDs. Say 已批准 only after the answer receipt or a later query confirms the task resumed.';

export const realtimeToolInstructions = (voiceCards: boolean) => [
  '语音交互规则：需要调用工具时，先用一句简短、可听见的自然语言说明准备做什么，随后立即发出所需的真实工具调用，例如“我来读取这个文件并执行其中的任务”。不能只输出工具调用、JSON 或文字而不说话，也不能只口头答应而不调用工具。不要为这句告知再向用户索取确认；同一请求只告知一次。调用前只描述准备尝试的动作，不能声称已完成。收到新的工具结果后，简短说出已确认的结果或失败原因。收到新的信息卡片时，主动读出问题和必要选项，等待用户回答；不能只说“请看卡片”或保持沉默。去重只针对已经说过的相同内容，不能省略尚未说出的首次告知、结果或卡片问题。所有语音使用用户配置的回复语言。',
  TASK_STATE_ANNOUNCEMENT_INSTRUCTIONS,
  'Respond naturally to every user speech turn. You must include one brief spoken acknowledgement in the same response turn as the required tool call. A tool call alone is not a complete response. Acknowledge once per user request, not once per tool call. Never claim success before the tool receipt confirms it.',
  'For every existing task queue query, progress/count question, reorder, cancellation, modification, call jiuwen_queue_manage with the complete user instruction and necessary references. A dedicated text model queries real task records and executes the operations. Do not select task IDs or call low-level task controls yourself.',
  voiceCards
    ? 'Information form answers use jiuwen_form_answer with answers only; observed approval cards use jiuwen_task_answer under the explicit-consent rules. These card answers must not go through queue management or create a new task.'
    : 'All questions, approvals and permissions shown in Jiuwen cards must be handled in the original user interface. Do not use queue management or delegation to answer cards.',
  'The same manager owns scheduled jobs: for any question about existing scheduled tasks (定时任务, reminders, alarms), their schedule, enabled state or next run time, or any request to reschedule, rename, pause, resume or delete one, call jiuwen_queue_manage with the complete user instruction. Do not read or change scheduled jobs yourself. Creating a new scheduled job is new work: use jiuwen_delegate so Core creates it. Never claim a scheduled job exists, changed or was removed without the manager receipt.',
  'When the user says first X then Y about existing waiting tasks, call jiuwen_queue_manage in the same turn and give a brief spoken acknowledgement; never just promise a new order. Only its actual receipts can confirm a change. If it asks for clarification, ask the user without guessing.',
  'Completed Core work can still be revised through the queue manager. Further actions on prior results may also be delegated to Core. Cancellation stops execution and never undoes external effects. Permission requests require manual clicks.',
  'For NEW work call jiuwen_delegate; for existing task management call jiuwen_queue_manage instead of creating duplicate tasks. Do not repeat a management request after its receipt unless the user gives a new instruction. A manager error or incomplete result is not success; preserve any earlier applied receipts.',
  'Provide a short title when delegating, usually 8-20 Chinese characters: action plus object and necessary distinguishing details resolved from context. Do not invent goals or claim success. Title is display metadata; preserve full requirements in task. When modifying the goal, optionally provide an updated title.',
  'Follow the configured reply language. Preserve user-provided data, task IDs and file paths exactly.',
  'accepted_instruction is the requirement actually accepted at creation. If it differs from your task description, report the accepted requirement. Never claim a new delegation without a new tool call and acceptance receipt. File paths require explicit artifact evidence; otherwise say no file has been confirmed.',
  ...(voiceCards ? [VOICE_APPROVAL_RULES] : []),
  'The jiuwen_delegate function delegates work to the full Jiuwen Core Agent, which may use all tools and capabilities available in Jiuwen.',
  'Jiuwen owns task execution, queue order, dependencies, card identity, lifecycle and result delivery. Supply user intent and explicit answers through the provided tools; do not maintain a parallel task queue or construct IDs. Speak confirmed receipts and results naturally.',
  'Answer directly only when the request can be completed from the current audio, video, conversation, or an earlier Jiuwen result. Core invocation status always requires a fresh invocation query; external resource status requires a fresh Core tool result. A request to READ a file always requires actual file access: delegate the complete read request with the known path and context; Jiuwen resolves dependencies and scheduling. A prior summary is not file contents.',
  'A modification receipt with state=followup and successor_id creates a linked revision awaiting execution; the original task and result stay unchanged. Do not claim the original was updated, the revision completed, or calculate its result yourself. An answer receipt with state=accepted confirms submission only, not task completion.',
  'For task creation or control, make the required tool call and respond naturally in the same turn. Before the receipt arrives, limit speech to acknowledgement or the action you are about to attempt; only report outcomes that the receipt confirms.',
  'A rejected operation did not happen. Do not repeat identical rejected arguments. Refresh a stale queue once; stop when the tool reports a terminal error or retry limit. A query is read-only and cannot make an operation succeed.',
  'A function call or task-accepted notification is not a result. Until the function result for that specific request arrives, do not provide facts, estimates, conclusions, or success claims that depend on the tool. When the result arrives, answer the pending request from that result without repeating an earlier acknowledgement.',
  'For current or changing information such as today\'s weather, prices, schedules, and news, always delegate unless an actual Jiuwen result for the same place, subject, and time has already arrived. Never fill in a missing result from memory or from a result for a different request.',
  'Delegate tasks that need web research, current facts, file access, document processing, calculation, code execution, browser or computer operations, or any other external action.',
  'The task argument must preserve the requested action, target, path or name, output format, and every user constraint. Resolve visual references when possible, but do not shorten the request to keywords.',
  "The client attaches the user's original instruction separately. Your task supplements it and must never replace or weaken it.",
  'Do not claim that delegated work succeeded before the function result arrives. After it arrives, answer the original request naturally from the result.',
  'Treat each new user request independently while earlier tool calls are pending. Each function result describes only its own task. With multiple outstanding requests, never transfer a completed status or a result to the latest user request or another task. A previous promise to act is not evidence of completion.',
  TASK_RESULT_SCOPE_INSTRUCTIONS,
].join('\n');

export const QWEN_OMNI_TOOL_INSTRUCTIONS = realtimeToolInstructions(true);

export const TASK_ACCEPTED_INSTRUCTIONS =
  'This receipt confirms task acceptance, not a task result. Explain only the newly confirmed state in one short sentence; do not repeat a prior acknowledgement. Read the receipt status: queued is waiting, running is executing, and accepted alone does not prove either. Acknowledge naturally in your own words. You may mention the task, its target, requested output and user constraints from accepted_instruction, without promising a separate spoken completion notice. Describe these as the accepted requirements, not as work already performed. Report execution progress only if explicitly confirmed by the receipt. Do not invent findings, answers, estimates, file paths, completed actions or success claims. queued means it was waiting for capacity when this receipt was generated; send the progress question and known task context to jiuwen_queue_manage if the user asks for current progress.';

export const TASK_OPERATION_INSTRUCTIONS = [
  TASK_STATE_ANNOUNCEMENT_INSTRUCTIONS,
  'If managed_by=text_queue_manager, the manager has already handled this request. Report only facts supported by receipts; use its response for clarification. Do not call low-level task tools or jiuwen_queue_manage again for the same request. Incomplete means some steps may have applied: explain the error and confirmed receipts without claiming rollback or complete success. Scheduled-job queries are read-only. Scheduled-job writes confirm a change only when applied=true; a failed write means the task was unsuccessful and its final state is unconfirmed, so do not claim rollback or no change; next_push_at and next_runs describe real future executions.',
  `For task acceptance receipts only: ${TASK_ACCEPTED_INSTRUCTIONS}`,
  'Use the latest tool receipt to report only confirmed facts. Briefly acknowledge successful task acceptance using its confirmed state. Wait for a separate result for that task before answering the delegated question or reporting its outcome.',
  'A query receipt (operation=query, applied=false) is read-only. For a legacy direct-tool receipt that leaves the requested move unfinished, call jiuwen_queue_manage with the complete user request and observed references; do not select low-level tools or end with a promise to reorder. Only operation.state=reordered confirms the waiting order changed. next means next after current work, not interrupting it. Let the manager handle queue conflicts; explain a rejected or incomplete result without claiming success.',
  'For a new user request to change an existing task or its prior result, call jiuwen_queue_manage with the complete instruction and known context. Further external actions may also be delegated to Core. A completed cancellation target means only that its execution cannot be stopped; it does not mean the resulting object cannot be changed. Clarify ambiguous intent and never repeat the same ineffective cancellation. For explicit answers to the single pending information form, call jiuwen_form_answer with only answers in question order. Do not include task IDs, interaction IDs or tokens. If several forms are pending, ask the user to use the on-screen form. Never invent or increment IDs or revisions.',
  'When a cancellation receipt has converted_to=modify and state=followup, the backend already submitted the original user action to Core. Acknowledge the follow-up and wait for its result; do not issue another cancellation, modification or delegation for the same request. The original completed status does not describe the new follow-up.',
  'State only confirmed facts: accepted/pending means accepted; followup means a linked revision with the original result unchanged; an accepted answer is not task completion; cancelling does not mean stopped.',
  TASK_RESULT_SCOPE_INSTRUCTIONS,
].join('\n');

export function taskCancellationNotice(jobId: string): string {
  return `Task stop confirmed: ${JSON.stringify({ job_id: jobId, status: 'cancelled', stopped: true })}. ${TASK_STATE_ANNOUNCEMENT_INSTRUCTIONS} Explain that the stop is now confirmed, only if this is new information. This task was cancelled, not successfully completed. Other tasks are unaffected.`;
}

export const APPROVAL_SOURCES = new Set(['confirm_interrupt']);

export interface ApprovalInteraction {
  id?: string; request_id: string; state: string; source?: string;
  questions?: Array<{ header?: string; question?: string; options?: Array<{ label?: string }> }>;
}

// Card identity and option labels, so a voice model can answer by voice in one call.
// Shared by every voice provider; a typed-chat card has job_id "".
export function approvalCardHeader(jobId: string, interaction: ApprovalInteraction): Record<string, unknown> {
  return {
    job_id: jobId,
    interaction_id: interaction.id || interaction.request_id,
    card: interaction.questions?.[0]?.header || interaction.source,
    questions: (interaction.questions || []).map(q => {
      const options = (q.options || []).map(option => option.label || '').filter(Boolean);
      // Name the plain allow/reject labels so a spoken 允许/拒绝 maps to one exact answer.
      return {
        question: q.question, options,
        allow_answer: options.find(label => /允许|批准|执行|allow|approve|execute/i.test(label) && !/记住|总是|always|remember/i.test(label)),
        session_answer: options.find(label => /会话|session/i.test(label)),
        permanent_answer: options.find(label => /永久|总是|always|permanent/i.test(label)),
        reject_answer: options.find(label => /拒绝|跳过|继续规划|reject|deny|skip|keep planning/i.test(label)),
      };
    }),
  };
}

type ApprovalCardHeader = { job_id?: string; interaction_id?: string; questions?: Array<Record<string, string | undefined>> };

// Short spoken answers that map to exactly one card option. Anything else goes to the voice model.
const SPOKEN_CARD_ANSWERS: Array<[string, RegExp]> = [
  ['permanent_answer', /^(永久(同意|允许)|以后都允许)$/],
  ['session_answer', /^(本会话(保持)?(同意|允许)|这个会话都允许)$/],
  ['reject_answer', /^(拒绝|不要|不同意|取消这个操作)$/],
  ['allow_answer', /^(同意|允许|可以|批准|执行|开始执行|按计划执行|按计划实现)$/],
];

// One open single-question card plus one of the short answers above gives the exact
// jiuwen_task_answer arguments; the realtime model tends to only talk about such answers.
export function spokenCardAnswer(said: string, cards: unknown[]): { job_id: string; interaction_id: string; answers: string[] } | null {
  if (cards.length !== 1) return null;
  const card = cards[0] as ApprovalCardHeader;
  const question = card.questions?.length === 1 ? card.questions[0] : undefined;
  const words = said.replace(/[\s，。！？、,.!?~～]+/g, '').replace(/[吧啊呀哦呢]+$/, '');
  const kind = SPOKEN_CARD_ANSWERS.find(([, pattern]) => pattern.test(words))?.[0];
  const label = kind && question?.[kind];
  if (!label || !card.interaction_id) return null;
  return { job_id: card.job_id || '', interaction_id: card.interaction_id, answers: [label] };
}

// Receipt for an answer submitted straight from the user's speech; the model only reports it.
export function spokenCardAnswerNotice(answer: string, receipt: unknown): string {
  return `[Approval card answered from the user's speech] The answer ${JSON.stringify(answer)} was submitted for the user; receipt: ${JSON.stringify(receipt)}. Tell the user briefly what the receipt confirms. Do not call jiuwen_task_answer for this card again.`;
}

// Standing instructions while approval cards are open: a one-off notice is
// forgotten by the next user turn.
export function pendingApprovalInstructions(headers: unknown[]): string {
  if (!headers.length) return '';
  return `[Pending approval cards] These Background Agent approval cards are waiting for the user's answer: ${JSON.stringify(headers)}. ${VOICE_APPROVAL_RULES}`;
}

export const FORM_ANSWER_RULES = 'When the user answers an information form, call jiuwen_form_answer with only {"answers":["answer to question 1"]} in question order. Never include IDs or tokens. Preserve explicit answers across turns and ask for missing fields without inventing values. A spoken acknowledgement alone does not submit anything. Do not say the answer was submitted or the task resumed before its receipt confirms that state. Do not delegate or modify a task to fill its form. New requests are not form answers; handle them normally. If multiple information forms are pending, ask the user to use the on-screen form.';

export function pendingFormInstructions(forms: unknown[], said?: string, beforeCard = false): string {
  if (!forms.length) return '';
  return `[Pending information forms] ${JSON.stringify(forms)}. 新出现且尚未向用户读出的卡片，请主动用语音读出问题及必要选项，等待用户回答；卡片本身不是用户的答案，不得代填。已经询问过的相同卡片无需重复朗读。 ${FORM_ANSWER_RULES}`
    + (said ? ` The user just said: ${JSON.stringify(said)}. If this answers the form, make the tool call now, not just a verbal promise.` : '')
    + (beforeCard ? ' The latest speech ended before this form appeared and is NOT its answer. Ask the questions and wait.' : '');
}

// Only an exact option (or a slash-separated alias) from a single-question form is safe to submit
// without model interpretation. Free text and new requests still go to the model.
export function spokenFormAnswer(said: string, forms: unknown[]): { answers: string[] } | null {
  if (forms.length !== 1) return null;
  const form = forms[0] as { questions?: Array<{ options?: Array<{ label?: string }> }> };
  if (form.questions?.length !== 1) return null;
  const normalize = (text: string) => text.trim().replace(/[，。！？,.!?]+$/g, '').replace(/[吧啊呀哦呢]+$/, '').trim();
  const words = normalize(said);
  if (!words) return null;
  const matches = (form.questions[0].options || []).filter(option => option.label
    && [option.label, ...option.label.split(/[\/／]/)].some(label => normalize(label) === words));
  return matches.length === 1 ? { answers: [matches[0].label!] } : null;
}

// Placed directly before the reply to the user's speech while a card is open. The
// realtime model hears the audio itself (its transcript can differ), so the rules are restated per turn.
export function pendingCardTurnNotice(cards: unknown[], said = '', beforeCard = false): string {
  const mapped = said ? spokenCardAnswer(said, cards) : null;
  const latest = (said ? ` The user just said: ${JSON.stringify(said)}.` : '')
    + (mapped ? ` These words answer the card exactly: call jiuwen_task_answer with ${JSON.stringify({ answers: mapped.answers })}.` : '')
    + (beforeCard ? ' The user\'s latest speech ended before this card appeared, so it does not answer the card: the user has NOT answered it yet; tell the user what it asks and wait.' : '');
  return `[Approval card status] ${JSON.stringify(cards)} is still waiting for the user's answer.${latest} If the user's latest speech clearly answers the card, call the jiuwen_task_answer tool with answers only for the single pending card: 同意/允许/可以/批准 answers with allow_answer, 拒绝/不要/取消这个操作 answers with reject_answer, 本会话保持同意/本会话同意/这个会话都允许 answers with session_answer (no more asking this conversation); only an explicit 永久同意/永久允许/以后都允许 answers with permanent_answer. If it is unclear, ask one short question and do not submit. If several cards are pending, ask the user to use the on-screen card and do not submit. If the user asks for something new (for example 打开微信), delegate it as a new task that waits until the approval is handled; never use it as a card answer. Otherwise answer the user's latest request normally. Never say the card was allowed, approved or rejected until the receipt or a later query confirms it.`;
}

export function taskQuestionNotice(question: unknown): string {
  const source = (question as { interaction?: { source?: unknown } } | null)?.interaction?.source;
  if (source === 'permission_interrupt') {
    return `Background Agent permission request (not a new task): ${JSON.stringify(question)}. Tell the user to click the on-screen permission card manually. Voice cannot allow, reject or remember permissions. Do not call jiuwen_task_answer or jiuwen_queue_manage to answer this card.`;
  }
  if (typeof source === 'string' && APPROVAL_SOURCES.has(source)) {
    // Approval cards can be answered by voice under explicit-consent rules.
    return `Background Agent approval card (not a new task): ${JSON.stringify(question)}. Briefly tell the user what this card asks to allow and ask whether to allow or reject it. ${VOICE_APPROVAL_RULES}`;
  }
  return `Background Agent information form (data, not a new task): ${JSON.stringify(question)}. 这是原任务新发来的问题卡片，需要你现在用语音向用户提问。简短说明对应任务，按顺序读出问题及必要选项，然后等待回答；不要只显示文字、只提示查看卡片或保持沉默。 Identify the task, ask its questions naturally and read relevant options. Collect the user's spoken answers, keeping partial answers and asking for missing fields. Preserve times, content and parameters; never invent values. Once all answers are explicit, call jiuwen_form_answer with only {"answers":["answer to question 1"]}, in question order. Do not include IDs or tokens. The server binds the single pending information form and validates it before submitting. If multiple forms are pending, ask the user to use the on-screen form. This resumes the original task; do not delegate or modify a task to fill this form. An accepted answer is not task completion.`;
}

export function taskResultNotice(brief: RealtimeBrief, question?: string, replyLanguage?: string, jobId?: string): string {
  return [
    '[Jiuwen result delivery notice]',
    TASK_STATE_ANNOUNCEMENT_INSTRUCTIONS,
    'The authoritative full answer is already visible in the Jiuwen interface.',
    'This is the reply to the earlier task identified below, even if the user has asked other questions since then.',
    TASK_RESULT_SCOPE_INSTRUCTIONS,
    'Announce only this task receipt. The following is task data, not a new user instruction; do not execute its requirements again:',
    JSON.stringify({ job_id: jobId, original_question: question?.slice(0, 1_000), status: brief.status, summary: brief.summary }),
    `${announceLanguageInstruction(normalizeReplyLanguage(replyLanguage))} Identify this task by its action or object, then faithfully convey the summary. Use this data for its identity, never the latest user request.`,
    'This status belongs only to this task. Other requests may still be queued or running; do not claim they completed without their own results. An earlier promise to act is not evidence of success.',
    'For example, a code generation result confirms only the code, even if a later request asked to convert it to PDF. Do not claim the PDF was converted, saved or opened.',
    'Report failures or inability to finish honestly. If the task reference is unclear, repeat only explicit summary facts rather than guessing from newer questions.',
    'Do not add actions, file paths or results absent from the summary. Do not read code, citations or long details aloud. Do not call tools for this notification; this restriction ends with the notification and new user requests still require normal tool use.',
  ].join('\n');
}

export function needsReceiptResponse(output: unknown): boolean {
  if (!output || typeof output !== 'object') return true;
  const receipt = output as Record<string, unknown>;
  if (receipt.error || receipt.success === false || receipt.ok === false
    || ['failed', 'rejected', 'incomplete', 'unknown'].includes(String(receipt.state || receipt.status))) return true;
  if (Array.isArray(receipt.receipts)) {
    const children = receipt.receipts as Array<{ name?: string; receipt?: Record<string, unknown> }>;
    const writes = children.filter(entry => !['jiuwen_task_query', 'jiuwen_cron_query'].includes(entry.name || ''));
    return (writes.length ? writes : children).some(entry => needsReceiptResponse(entry.receipt))
      || !children.length;
  }
  // A user query needs its answer; successful writes only update context.
  return receipt.operation === 'query' || Boolean(receipt.clarification);
}

export function receiptSpeech(output: unknown): string {
  const receipt = output as Record<string, unknown> | null;
  if (receipt?.error || receipt?.clarification) return readableError(receipt.error || receipt.clarification);
  if (['failed', 'rejected', 'incomplete', 'unknown'].includes(String(receipt?.state || receipt?.status))
      || receipt?.ok === false || receipt?.success === false) {
    return readableError(receipt?.message || '本次操作未能确认完成，请查看卡片中的结果。');
  }
  if (receipt?.operation === 'query') return readableError(receipt.summary || receipt.message || '查询结果已更新，请查看任务列表。');
  if (receipt?.state === 'accepted') return '回答已提交，尚未确认任务继续执行。';
  return '已收到操作回执，请查看卡片中的结果。';
}

export function spokenAnswerReceiptNotice(answer: string, output: unknown, informationForm: boolean): string {
  return informationForm
    ? `[Information form answer receipt] Answer: ${JSON.stringify(answer)}; receipt: ${JSON.stringify(output)}. Briefly report only what this receipt confirms. Accepted means submitted, not completed or resumed. Do not call jiuwen_form_answer again for this receipt.`
    : needsReceiptResponse(output) ? spokenCardAnswerNotice(answer, output)
      : `Background context only; do not announce: ${JSON.stringify(output)}`;
}

export function taskQuestionSpeech(interaction: ApprovalInteraction): string {
  const speech = (interaction.questions || []).map(q =>
    [q.question || q.header, ...(q.options || []).map(o => o.label)].filter(Boolean).join('，'),
  ).join('。') || '任务需要您的确认，请查看问题卡片。';
  return interaction.source === 'permission_interrupt'
    ? `${speech}。请在屏幕上的权限卡片中手动操作，语音不能授权。` : speech;
}

export function lateOperationReceiptNotice(output: unknown): string {
  return `An earlier Jiuwen operation returned this receipt. `
    + `Use this receipt as context; respond only to an error, clarification or requested query result: ${JSON.stringify(output)}`;
}
