/**
 * Minimalist semantic icon mapping for the Swarm Replay Stage.
 *
 * Uses thin-stroke Lucide icons (strokeWidth 1.75) inheriting `currentColor` so every glyph
 * adapts naturally to host semantic tokens without hardcoded colors.
 */

import {
  AlertCircle,
  CheckCircle2,
  ClipboardCheck,
  Compass,
  Cpu,
  FileText,
  MessageSquare,
  Search,
  Sparkles,
  Terminal,
  Users,
  Wrench,
} from 'lucide-react';
import type { ReplayActivityKind, ReplayActivityStatus, ReplayLane } from './replayTimeline';
import type { ReplayLaneState } from './replayFrame';

const ICON_STROKE = 1.75;

/** Render a minimalist tool-specific icon derived from the bare tool name. */
export function ToolGlyph({ toolName, size = 13 }: { toolName?: string; size?: number }) {
  const lower = (toolName ?? '').toLowerCase();
  if (/bash|shell|exec|cmd|command|terminal/.test(lower)) {
    return <Terminal size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (/task|todo|checklist/.test(lower)) {
    return <ClipboardCheck size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (/read|write|edit|file|patch|notebook|doc/.test(lower)) {
    return <FileText size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (/search|grep|glob|find|web|fetch|browse/.test(lower)) {
    return <Search size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (/spawn|team|member|agent|delegate/.test(lower)) {
    return <Users size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (/send|mail|message|notify|inbox/.test(lower)) {
    return <MessageSquare size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  return <Wrench size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
}

/** Render a minimalist semantic icon for any replay activity or event row. */
export function ActivityGlyph({
  kind,
  toolName,
  status,
  size = 13,
}: {
  kind: ReplayActivityKind;
  toolName?: string;
  status?: ReplayActivityStatus;
  size?: number;
}) {
  if (status === 'error') {
    return <AlertCircle size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (kind === 'tool') {
    return <ToolGlyph toolName={toolName} size={size} />;
  }
  if (kind === 'message') {
    return <MessageSquare size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  return <Sparkles size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
}

/** Render a minimalist avatar glyph reflecting agent role and live status. */
export function LaneRoleGlyph({
  kind,
  state,
  size = 15,
}: {
  kind: ReplayLane['kind'];
  state: ReplayLaneState;
  size?: number;
}) {
  if (state === 'error') {
    return <AlertCircle size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (state === 'completed') {
    return <CheckCircle2 size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  if (kind === 'team_leader' || kind === 'main_agent') {
    return <Compass size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
  }
  return <Cpu size={size} strokeWidth={ICON_STROKE} aria-hidden="true" />;
}
