// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { isEnterprise } from '../edition';
import type { AskUserQuestionPayload } from '../types/websocket';
import { useChatStore } from './chatStore';
import { permissionQuestionKind } from './pendingQuestionQueue';

// Live pushes and team.list snapshots use the same wire format.
export function enqueueQuestionEvent(key: string, questionPayload: Record<string, unknown>): void {
  const evolutionMeta =
    questionPayload.evolution_meta && typeof questionPayload.evolution_meta === 'object'
      ? (questionPayload.evolution_meta as Record<string, unknown>)
      : questionPayload._evolution_meta && typeof questionPayload._evolution_meta === 'object'
        ? (questionPayload._evolution_meta as Record<string, unknown>)
        : undefined;
  const questions = Array.isArray(questionPayload.questions) ? questionPayload.questions : [];
  const approvalSchema =
    typeof questionPayload.approval_schema === 'string'
      ? questionPayload.approval_schema
      : undefined;
  const planApprovalKind =
    typeof questionPayload.plan_approval_kind === 'string'
      ? questionPayload.plan_approval_kind
      : undefined;
  const planContent =
    typeof questionPayload.plan_content === 'string'
      ? questionPayload.plan_content
      : undefined;
  const planLanguage =
    questionPayload.plan_language === 'cn' || questionPayload.plan_language === 'en'
      ? questionPayload.plan_language
      : undefined;
  const teamApproval = questionPayload.source === 'permission_interrupt' && isEnterprise()
    && (questionPayload.role === 'leader' || questionPayload.role === 'teammate')
    && permissionQuestionKind(questions) === 'legacy';
  const normalizedPayload: AskUserQuestionPayload = {
    ...(teamApproval ? { teamApprovalOwner: String(questionPayload.member_name || questionPayload.role) } : {}),
    skill_approval_card: (questionPayload.skill_approval_card ?? questionPayload['x-skill-approval-card']) as AskUserQuestionPayload['skill_approval_card'],
    request_id: typeof questionPayload.request_id === 'string' ? questionPayload.request_id : '',
    source: typeof questionPayload.source === 'string' ? questionPayload.source : undefined,
    questions,
    ...(typeof questionPayload.duplex_job_id === 'string'
      ? { duplexJobId: questionPayload.duplex_job_id } : {}),
    ...(typeof questionPayload.interrupt_id === 'string' && questionPayload.interrupt_id
      ? { interruptId: questionPayload.interrupt_id } : {}),
    ...(approvalSchema ? { approvalSchema } : {}),
    ...(evolutionMeta ? { evolutionMeta } : {}),
    ...(planApprovalKind ? { planApprovalKind } : {}),
    ...(planContent !== undefined ? { planContent } : {}),
    ...(planLanguage ? { planLanguage } : {}),
    ...(questionPayload.swarmflow_meta && typeof questionPayload.swarmflow_meta === 'object'
      ? { swarmflowMeta: questionPayload.swarmflow_meta as AskUserQuestionPayload['swarmflowMeta'] }
      : {}),
  };

  const chat = useChatStore.getState();
  // History or a prior snapshot may already contain this version of the plan.
  if (planApprovalKind === 'plan_approval' && planContent && normalizedPayload.request_id) {
    const id = `plan-${normalizedPayload.request_id}`;
    if (!chat.getRuntime(key)?.messages.some((message) => message.id === id)) {
      chat.addMessage(key, { id, role: 'assistant', content: planContent, timestamp: new Date().toISOString() });
    }
  }
  chat.enqueuePendingQuestion(key, normalizedPayload);
}
