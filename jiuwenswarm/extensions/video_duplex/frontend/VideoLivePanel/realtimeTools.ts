import { TASK_OPERATION_INSTRUCTIONS, taskResultNotice } from './taskPrompts.js';
export const REALTIME_DELEGATE_TOOL_NAME = 'jiuwen_delegate';
const REALTIME_LEGACY_RESEARCH_TOOL_NAME = 'jiuwen_research';
export { QWEN_OMNI_TOOL_INSTRUCTIONS } from './taskPrompts.js';

export interface RealtimeFunctionCall {
  name: string;
  callId: string;
  arguments: string;
  task: string;
  originalInstruction?: string;
  inputId?: string;
}

const REALTIME_DELEGATE_ARGUMENT_NAMES = ['task', 'query', 'instruction', 'request'] as const;

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function parseRealtimeFunctionCall(event: Record<string, unknown>): RealtimeFunctionCall | null {
  if (event.type !== 'response.function_call_arguments.done') return null;
  return validateRealtimeFunctionCall(String(event.name || ''), String(event.call_id || ''), event.arguments);
}

export function validateRealtimeFunctionCall(name: string, callId: string, argumentsValue: unknown): RealtimeFunctionCall | null {
  const result = inspectToolCall(name, callId, argumentsValue);
  return 'reason' in result ? null : result;
}

export function inspectToolCall(name: string, callId: string, argumentsValue: unknown):
  RealtimeFunctionCall | { reason: string } {
  name = name.trim();
  callId = callId.trim();
  let rawArguments =
    typeof argumentsValue === 'string' ? argumentsValue.trim() : JSON.stringify(argumentsValue || {});
  const isDelegate = name === REALTIME_DELEGATE_TOOL_NAME;
  const isLegacyResearch = name === REALTIME_LEGACY_RESEARCH_TOOL_NAME;
  const isManagement = [
    'jiuwen_form_answer',
    'jiuwen_queue_manage',
    'jiuwen_task_query',
    'jiuwen_task_cancel',
    'jiuwen_task_modify',
    'jiuwen_task_reorder',
    'jiuwen_task_answer',
  ].includes(name);
  if (!isDelegate && !isLegacyResearch && !isManagement) return { reason: 'unknown_tool' };
  if (!callId || callId.length > 200) return { reason: 'invalid_call_id' };
  if (!rawArguments || argumentsValue == null) return { reason: 'missing_arguments' };
  try {
    const argumentsObject = asRecord(typeof argumentsValue === 'string' ? JSON.parse(rawArguments) : argumentsValue);
    if (!argumentsObject) return { reason: 'expected_object' };
    if (name === 'jiuwen_form_answer' || name === 'jiuwen_task_answer') {
      const answers = argumentsObject.answers;
      if ((name === 'jiuwen_form_answer' && Object.keys(argumentsObject).length !== 1) || !Array.isArray(answers) ||
        !answers.length || answers.length > 32 || answers.some(answer =>
          typeof answer !== 'string' || !answer.trim() || answer.length > 4000)) return { reason: 'invalid_answers' };
      if (name === 'jiuwen_form_answer') return { name, callId, arguments: rawArguments, task: name };
    }
    if ('title' in argumentsObject && (
      typeof argumentsObject.title !== 'string' || !argumentsObject.title.trim() ||
      argumentsObject.title.length > 80 || /[\r\n]/.test(argumentsObject.title)
    )) {
      if (!isDelegate) return { reason: 'invalid_title' };
      // Display metadata must not prevent dispatch of an otherwise valid task.
      const { title: _ignored, ...parameters } = argumentsObject;
      rawArguments = JSON.stringify(parameters);
    }
    if (name === 'jiuwen_queue_manage') {
      const instruction = argumentsObject.instruction;
      if (Object.keys(argumentsObject).length !== 1 || typeof instruction !== 'string' ||
        !instruction.trim() || instruction.length > 16_000) return { reason: 'invalid_instruction' };
      return { name, callId, arguments: rawArguments, task: instruction.trim() };
    }
    if (isManagement) return { name, callId, arguments: rawArguments, task: name };
    const schedulingKeys = ['independent', 'depends_on', 'resources', 'title'];
    const taskKeys = Object.keys(argumentsObject).filter((key) => !schedulingKeys.includes(key));
    if (!taskKeys.length) return { reason: 'missing_task' };
    if (taskKeys.length !== 1 || (isLegacyResearch && Object.keys(argumentsObject).length !== 1)) return { reason: 'ambiguous_or_extra_fields' };
    if ('independent' in argumentsObject && typeof argumentsObject.independent !== 'boolean') return { reason: 'invalid_independent' };
    for (const key of ['depends_on', 'resources']) {
      if (!(key in argumentsObject)) continue;
      const values = argumentsObject[key];
      if (
        !Array.isArray(values) ||
        values.length > 32 ||
        values.some((value) => typeof value !== 'string' || !value.trim() || value.length > 256)
      )
        return { reason: 'invalid_' + key };
    }
    const argumentName = isDelegate
      ? REALTIME_DELEGATE_ARGUMENT_NAMES.find((key) => typeof argumentsObject[key] === 'string')
      : 'query';
    if (!argumentName || typeof argumentsObject[argumentName] !== 'string') return { reason: 'missing_or_non_string_task' };
    const task = argumentsObject[argumentName].trim();
    if (!task || task.length > 16_000) return { reason: 'empty_or_oversize_task' };
    return { name, callId, arguments: rawArguments, task };
  } catch {
    return { reason: 'invalid_json' };
  }
}

export function createQwenOmniToolOutputEvent(callId: string, output: string): Record<string, unknown> {
  return {
    type: 'conversation.item.create',
    item: {
      type: 'function_call_output',
      call_id: callId,
      output,
    },
  };
}

export interface RealtimeToolResultContext {
  jobId: string;
  turnId?: string;
  question: string;
}

export function createQwenOmniToolFollowupEvent(
  brief: RealtimeBrief,
  context?: RealtimeToolResultContext,
  replyLanguage?: string,
): Record<string, unknown> {
  return {
    type: 'conversation.item.create',
    item: {
      type: 'message',
      role: 'user',
      content: [
        {
          type: 'input_text',
          text: taskResultNotice(brief, context?.question, replyLanguage, context?.jobId),
        },
      ],
    },
  };
}

export function createQwenOmniBriefOutputEvent(
  callId: string,
  brief: RealtimeBrief,
  context?: RealtimeToolResultContext,
): Record<string, unknown> {
  return createQwenOmniToolOutputEvent(
    callId,
    JSON.stringify({
      ...brief,
      ...(context
        ? {
            task_context: {
              job_id: context.jobId,
              turn_id: context.turnId,
              original_question: context.question.slice(0, 1_000),
            },
          }
        : {}),
    }),
  );
}

export function createQwenOmniResponseEvent(): Record<string, unknown> {
  return { type: 'response.create' };
}

export function createQwenOmniOperationResponseEvent(): Record<string, unknown> {
  return {
    type: 'response.create',
    response: {
      instructions: TASK_OPERATION_INSTRUCTIONS,
    },
  };
}
import type { RealtimeBrief } from './types.js';

// Compatibility exports for existing Qwen protocol consumers.
export type QwenOmniFunctionCall = RealtimeFunctionCall;
export const parseQwenOmniFunctionCall = parseRealtimeFunctionCall;
export const QWEN_OMNI_DELEGATE_TOOL_NAME = REALTIME_DELEGATE_TOOL_NAME;

/** Compatibility type for the former tool helper API. */
export type QwenOmniToolResultContext = RealtimeToolResultContext;

export function createQwenOmniToolResultEvents(
  callId: string,
  brief: RealtimeBrief,
  context?: QwenOmniToolResultContext,
  replyLanguage?: string,
): Array<Record<string, unknown>> {
  return [
    createQwenOmniBriefOutputEvent(callId, brief, context),
    createQwenOmniToolFollowupEvent(brief, context, replyLanguage),
    createQwenOmniResponseEvent(),
  ];
}

