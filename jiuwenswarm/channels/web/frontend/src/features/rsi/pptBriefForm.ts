export interface PptBrief {
  topic: string;
  presentation_goal?: string;
  usage_scenario?: string;
  audience?: string;
  key_message?: string;
  narrative_structure?: string;
  presentation_style?: string;
  visual_style?: string;
  output_constraints?: {
    slide_count?: string;
    duration?: string;
    language?: string;
    speaker_notes?: string;
  };
}

export interface PptBriefQuestionItem {
  id: string;
  title: string;
  kind?: 'single' | 'multiple' | 'text';
  required?: boolean;
  options: { id: string; label: string; description?: string }[];
}
