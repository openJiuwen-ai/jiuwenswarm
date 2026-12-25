/**
 * 交互问答「确认后回显」的消息序列化。
 *
 * 交互类弹窗（ask_user）提交后，前端本地合成一条 assistant 消息插入对话流，
 * 内容以 `qa.summary:` 前缀 + JSON 编码。MessageItem 检测到该前缀时渲染
 * QaSummaryCard。授权类弹窗不回显，故不使用此模块。
 */

export const QA_SUMMARY_PREFIX = 'qa.summary:';

export interface QaSummaryItem {
  header?: string;
  question: string;
  /** 用户选中的选项标签 + 自定义输入（若有），已合并为展示用字符串数组 */
  answers: string[];
  /** Preserve non-secret choices while treating unclassified legacy answers conservatively. */
  answerSources?: Array<'option' | 'input' | 'skipped'>;
}

export interface QaSummaryData {
  title?: string;
  items: QaSummaryItem[];
}

const MASKED_ANSWER = '••••••';
const SENSITIVE_QUESTION_MARKERS = [
  'access token',
  'client secret',
  'api key',
  'password',
  'token',
  'secret',
  '密码',
  '口令',
  '令牌',
  '密钥',
  '秘钥',
];

export function isSensitiveQuestion(question: string): boolean {
  return SENSITIVE_QUESTION_MARKERS.some((marker) => question.toLocaleLowerCase().includes(marker));
}

function maskSensitiveSummary(data: QaSummaryData): QaSummaryData {
  return {
    ...data,
    items: data.items.map((item) => ({
      ...item,
      answers: isSensitiveQuestion(item.question)
        ? item.answers.map((answer, index) => {
            const source = Array.isArray(item.answerSources) ? item.answerSources[index] : undefined;
            return source === 'option' || source === 'skipped' ? answer : MASKED_ANSWER;
          })
        : [...item.answers],
    })),
  };
}

export function buildQaSummaryContent(data: QaSummaryData, questionLabel?: string): string {
  // Redact against the original question before replacing a repeated prompt with a short label.
  const summary = maskSensitiveSummary(data);
  if (questionLabel) {
    for (const item of summary.items) item.question = questionLabel;
  }
  return QA_SUMMARY_PREFIX + JSON.stringify(summary);
}

export function isQaSummaryContent(content: string | undefined | null): boolean {
  return typeof content === 'string' && content.startsWith(QA_SUMMARY_PREFIX);
}

export function parseQaSummaryContent(content: string): QaSummaryData | null {
  if (!isQaSummaryContent(content)) return null;
  try {
    const raw = content.slice(QA_SUMMARY_PREFIX.length);
    const parsed = JSON.parse(raw) as QaSummaryData;
    if (!parsed || !Array.isArray(parsed.items)) return null;
    return maskSensitiveSummary(parsed);
  } catch {
    return null;
  }
}
