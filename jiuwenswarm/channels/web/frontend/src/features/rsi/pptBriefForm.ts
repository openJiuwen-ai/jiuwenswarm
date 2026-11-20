export interface PptBrief {
  input_kind: 'topic' | 'material' | 'template' | 'edit';
  topic: string;
  audience?: string;
  presentation_purpose?: string;
  slide_count?: { target?: number | null; min?: number | null; max?: number | null } | null;
  material_paths?: string[];
  source_pptx?: string;
  template_branch?: 'fill' | 'preset' | 'adapt' | 'fill-direct' | null;
  template_reason?: string;
  hard_requirements?: string[];
  visual_requirements?: string;
  status?: 'confirmed';
}

export interface PptBriefQuestionItem {
  id: string;
  title: string;
  options: { id: string; label: string; description?: string }[];
}

export type BriefForm = Record<'topic' | 'audience' | 'presentation_purpose' | 'target' | 'min' | 'max' |
  'material_paths' | 'hard_requirements' | 'visual_requirements' | 'input_kind' | 'template_branch' | 'template_reason', string>;

export function briefToForm(brief: PptBrief | null): BriefForm {
  return {
    topic: brief?.topic ?? '', audience: brief?.audience ?? '', presentation_purpose: brief?.presentation_purpose ?? '',
    target: String(brief?.slide_count?.target ?? ''), min: String(brief?.slide_count?.min ?? ''), max: String(brief?.slide_count?.max ?? ''),
    material_paths: (brief?.material_paths ?? []).join('\n'), hard_requirements: (brief?.hard_requirements ?? []).join('\n'),
    visual_requirements: brief?.visual_requirements ?? '', input_kind: brief?.input_kind ?? 'topic',
    template_branch: brief?.template_branch ?? '', template_reason: brief?.template_reason ?? '',
  };
}

export function formToBrief(form: BriefForm): PptBrief {
  const topic = form.topic.trim();
  if (!topic) throw new Error('请填写主题');
  const count = (key: 'target' | 'min' | 'max') => {
    const text = form[key].trim();
    if (!text) return null;
    const value = Number(text);
    if (!Number.isSafeInteger(value) || value < 1) throw new Error('页数必须为正整数');
    return value;
  };
  const target = count('target'), min = count('min'), max = count('max');
  if (min != null && max != null && min > max) throw new Error('最少页数不能超过最多页数');
  if (target != null && ((min != null && target < min) || (max != null && target > max))) throw new Error('目标页数必须在页数范围内');
  const lines = (text: string) => text.split('\n').map(value => value.trim()).filter(Boolean);
  const material_paths = lines(form.material_paths);
  const input_kind = material_paths.length && ['material', 'template'].includes(form.input_kind)
    ? form.input_kind as 'material' | 'template' : 'topic';
  return {
    topic, input_kind, audience: form.audience.trim(), presentation_purpose: form.presentation_purpose.trim(),
    slide_count: target == null && min == null && max == null ? null : { target, min, max },
    material_paths, hard_requirements: lines(form.hard_requirements), visual_requirements: form.visual_requirements.trim(),
    source_pptx: '', template_branch: input_kind === 'template' ? (form.template_branch || 'adapt') as PptBrief['template_branch'] : null,
    template_reason: input_kind === 'template' ? form.template_reason.trim() : '', status: 'confirmed',
  };
}
