/**
 * 前端 Mock：意图确认后的「大纲构建」展示数据。
 * 后续可替换为后端 outline WAIT_USER 契约。
 */
import type { PptBriefQuestionItem } from './pptBriefForm';

export interface PptOutlineSlide {
  index: number;
  title: string;
  description: string;
  badge?: 'cover' | 'closing' | null;
}

export interface PptOutlineMock {
  thinking: string;
  slides: PptOutlineSlide[];
}

const CUSTOM_PREFIX = 'custom:';

function labelOf(
  questions: PptBriefQuestionItem[],
  answers: Record<string, string>,
  questionId: string,
): string {
  const value = answers[questionId] ?? '';
  if (value.startsWith(CUSTOM_PREFIX)) return value.slice(CUSTOM_PREFIX.length).trim();
  const question = questions.find(item => item.id === questionId);
  const option = question?.options.find(item => item.id === value);
  return option?.label || option?.description || value || '';
}

function pickAnswerLabels(questions: PptBriefQuestionItem[], answers: Record<string, string>): string[] {
  return questions
    .map(item => labelOf(questions, answers, item.id))
    .filter(Boolean);
}

/** 根据指令与问卷选项拼一份可展示的 5 页大纲（仅前端 mock）。 */
export function buildMockOutline(
  requirement: string | null | undefined,
  questions: PptBriefQuestionItem[],
  answers: Record<string, string>,
): PptOutlineMock {
  const instruction = (requirement || '').trim() || '演示文稿优化';
  const labels = pickAnswerLabels(questions, answers);
  const audience = labels.find(text => /学|年级|学生|受众|小学|初中|高中/.test(text)) || '目标受众';
  const focus = labels.find(text => /国庆|历史|由来|成就|爱国|内容|侧重|主线/.test(text)) || labels[0] || '主题内容';
  const style = labels.find(text => /风|视觉|红金|插画|简约|纪实/.test(text)) || '视觉风格待定';
  const form = labels.find(text => /课堂|互动|班会|讲解/.test(text)) || '教学讲解';

  const isKids = /小学|低年级|小朋友|儿童/.test(`${audience}${instruction}`);
  const isNationalDay = /国庆|开国|祖国/.test(`${instruction}${focus}`);

  if (isNationalDay) {
    const coverTitle = isKids ? '祖国妈妈的生日' : '国庆主题开篇';
    const coverDesc = isKids
      ? '副标题：给小朋友的国庆故事'
      : `副标题：面向${audience}的国庆教学课件`;
    return {
      thinking: [
        `按确认后的意图，采用 5 页结构：封面 → 背景铺垫 → 高光叙事 → 现实连接 → 互动收束。`,
        `内容主线侧重「${focus}」，受众更接近「${audience}」，课堂形态为「${form}」。`,
        `视觉上采用「${style}」；封面与致谢页强化仪式感，中间页以图文配合讲解与互动提问。`,
        `本大纲为前端 Mock 预览，确认后才会开始真正生成 PPT。`,
      ].join('\n'),
      slides: [
        {
          index: 1,
          title: coverTitle,
          description: coverDesc,
          badge: 'cover',
        },
        {
          index: 2,
          title: isKids ? '新中国的诞生' : '国庆由来与历史脉络',
          description: isKids
            ? '讲述旧中国艰难岁月，引出人民渴望和平与建立新国家的愿望，解释为何需要庆祝新中国成立。'
            : '围绕国庆日确立背景、纪念意义与基本史实展开，建立后续讲解的共同认知。',
          badge: null,
        },
        {
          index: 3,
          title: isKids ? '开国大典盛况' : '开国大典与国家象征',
          description: isKids
            ? '聚焦1949年10月1日，描绘毛泽东主席宣布成立、阅兵式及群众欢呼的历史高光时刻。'
            : '呈现开国大典关键节点，并过渡到国旗、国歌、国徽等符号认知。',
          badge: null,
        },
        {
          index: 4,
          title: isKids ? '今天的国庆节' : '今天的国庆与爱国行动',
          description: isKids
            ? '连接历史与现实，展示国旗国歌符号，解释每年10月1日放假庆祝的意义，激发爱国情感。'
            : '把历史记忆接到当代生活：节日意义、国家发展成就与可参与的爱国行动。',
          badge: null,
        },
        {
          index: 5,
          title: isKids ? '祝福伟大祖国' : '互动小结与祝福',
          description: isKids
            ? '温馨互动提问与祝福，引导小朋友表达对祖国的爱，巩固学习成果。'
            : '以提问与祝福收束课堂，复盘本课要点并引导学生表达爱国情感。',
          badge: 'closing',
        },
      ],
    };
  }

  const topic = instruction.length > 24 ? `${instruction.slice(0, 24)}…` : instruction;
  return {
    thinking: [
      `已根据意图确认结果搭建 5 页内容框架：封面、核心讲解、展开、应用、收束。`,
      `指令摘要：「${topic}」。已吸收选项：${labels.slice(0, 3).join('；') || '默认推荐'}。`,
      `本大纲为前端 Mock 预览，确认后才会开始真正生成 PPT。`,
    ].join('\n'),
    slides: [
      {
        index: 1,
        title: '封面开篇',
        description: `副标题：${topic}`,
        badge: 'cover',
      },
      {
        index: 2,
        title: '背景与目标',
        description: `面向「${audience}」，说明本次演示要解决的问题与学习/沟通目标。`,
        badge: null,
      },
      {
        index: 3,
        title: '核心内容',
        description: `围绕「${focus}」展开关键知识点与论据，控制单页信息密度。`,
        badge: null,
      },
      {
        index: 4,
        title: '案例与应用',
        description: `结合「${form}」场景给出示例、互动点或行动建议，强化可落地性。`,
        badge: null,
      },
      {
        index: 5,
        title: '总结与致谢',
        description: `复盘要点并收束，视觉风格参考「${style}」。`,
        badge: 'closing',
      },
    ],
  };
}
