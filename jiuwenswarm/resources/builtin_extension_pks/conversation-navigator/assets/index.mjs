/**
 * 内置页内插件「对话定位」。
 *
 * 列出当前会话里用户的每一条提问，点击后由宿主把时间线定位到该提问并短暂高亮。
 * 宿主把它浮在对话右侧中部：平时只显示刻度，悬停时展开这份列表，列表每一行行尾的横线与刻度对齐。
 * 宿主通过 `conversation.current_query` 事件告知阅读位置变化，列表项的 `active` 标出当前提问，这一行的横线最长。
 * 本模块只使用宿主能力 `ops.conversation.queries()`、`ops.conversation.reveal(key)` 与
 * `ops.ui.render()`：不读取宿主状态，也不操作时间线。
 */

const VIEW_ID = 'panel';
const QUERIES_EVENT = 'conversation.queries';
const CURRENT_QUERY_EVENT = 'conversation.current_query';
/** 协议限制每个容器的 children 最多 100 项，列表按这个大小分段。 */
const CHUNK_SIZE = 100;
/**
 * 一页显示的行数。协议限制整棵树不超过 512 个节点，所以提问很多时不一次展开更多行，而是分页：
 * 第 0 页是最新的一页，翻页后行数不变，节点数始终在预算内。
 */
const PAGE_SIZE = 300;
/** 只保留最近访问会话的视图状态。 */
const MAX_REMEMBERED_SESSIONS = 20;

const TEXT = {
  title: { zh: '对话定位', en: 'Conversation navigator' },
  search: { zh: '搜索提问', en: 'Search questions' },
  showEarlier: { zh: '显示更早的提问', en: 'Show earlier questions' },
  showNewer: { zh: '显示更新的提问', en: 'Show newer questions' },
  empty: { zh: '这个会话还没有提问', en: 'No questions in this conversation yet' },
  noMatch: { zh: '没有匹配的提问', en: 'No matching questions' },
  unavailable: { zh: '当前界面不支持对话定位', en: 'Conversation navigation is not available here' },
  attachments: { zh: '个附件', en: 'attachments' },
  supplemental: { zh: '补充输入', en: 'Supplement' },
};

/**
 * 每行只占一行（28px，与宿主刻度的间距一致），过长的预览以省略号结尾，列表高度才稳定在「十条提问」。
 * 行尾的横线由样式表画在按钮上，右缘与宿主收起时的刻度对齐。
 */
const ROW_STYLE = {
  display: 'block', flex: 'none', height: 28, lineHeight: '28px',
  padding: '0 28px 0 4px', textAlign: 'left', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
  fontSize: 12, color: 'var(--color-text-secondary)',
};
const LIST_STYLE = { flexGrow: 1, minHeight: 0, overflowY: 'auto' };
/** 行尾横线：默认 10px，悬停 16px，当前提问 22px（与宿主刻度一致）；列表不显示滚动条，仍可用滚轮滚动。 */
const STYLE_SHEET = `
  .cn-list { scrollbar-width: none; }
  .cn-list::-webkit-scrollbar { display: none; }
  .cn-row { position: relative; }
  .cn-row::after {
    content: '';
    position: absolute;
    right: 8px;
    top: 50%;
    width: 10px;
    height: 2px;
    border-radius: 1px;
    background: var(--color-text-weak);
    transform: translateY(-50%);
    transition: width 0.12s ease, background-color 0.12s ease;
  }
  .cn-row:hover::after { width: 16px; background: var(--color-text-secondary); }
  .cn-row--active::after { width: 22px; background: var(--color-action-primary); }
`;

/** 每个会话的视图状态：最新提问列表、搜索词与已展开的行数。只存在于当前页面的内存中。 */
const views = new Map();

function pick(label, locale) {
  return label[locale] ?? label.en;
}

function viewState(sessionId) {
  const key = sessionId ?? '';
  let view = views.get(key);
  if (!view) {
    view = { queries: [], term: '', page: 0, unavailable: false };
    views.set(key, view);
    while (views.size > MAX_REMEMBERED_SESSIONS) views.delete(views.keys().next().value);
  }
  return view;
}

/**
 * 当前页的提问：按搜索词过滤后，从最新的一页开始往前翻，`page` 越大越早。
 * `older` 和 `newer` 是还能翻到更早、更新的条数。
 */
export function pageOfQueries(queries, term, page) {
  const needle = String(term ?? '').trim().toLowerCase();
  const matches = needle
    ? queries.filter((query) => query.text.toLowerCase().includes(needle))
    : queries;
  const end = Math.max(0, matches.length - page * PAGE_SIZE);
  const start = Math.max(0, end - PAGE_SIZE);
  return { matches, rows: matches.slice(start, end), older: start, newer: matches.length - end };
}

/** 一行的文案：预览为主，附件数与「补充输入」作为简短标记。 */
export function rowLabel(query, locale) {
  const attachments = query.attachments > 0 ? `${query.attachments} ${pick(TEXT.attachments, locale)}` : '';
  const parts = [];
  if (query.supplemental) parts.push(`[${pick(TEXT.supplemental, locale)}]`);
  parts.push(query.text || attachments);
  if (query.text && attachments) parts.push(`(${attachments})`);
  return parts.join(' ').trim();
}

function rowNode(query, locale) {
  return {
    component: 'Button',
    props: {
      type: 'text',
      block: true,
      value: rowLabel(query, locale),
      style: ROW_STYLE,
      // 宿主在列表里标出当前阅读位置对应的提问（active），这一行行尾的横线最长。
      className: query.active ? 'cn-row cn-row--active' : 'cn-row',
    },
    events: { 'ui.click': { id: 'reveal', args: { key: query.key } } },
  };
}

function emptyNode(view, locale) {
  const description = view.unavailable
    ? TEXT.unavailable
    : view.term.trim() ? TEXT.noMatch : TEXT.empty;
  return { component: 'Empty', props: { image: 'simple', description: pick(description, locale) } };
}

/** 面板的声明式组件树：搜索框与可滚动的提问列表；没有提问或没有匹配时显示空态。 */
export function buildTree(view, locale) {
  const { rows, older, newer } = pageOfQueries(view.queries, view.term, view.page);
  const children = [];
  const pager = (value, actionId) => ({
    component: 'Button',
    props: { type: 'text', size: 'small', block: true, value },
    events: { 'ui.click': { id: actionId } },
  });
  if (older > 0) children.push(pager(`${pick(TEXT.showEarlier, locale)} (${older})`, 'show-earlier'));
  children.push({
    component: 'Input',
    props: {
      value: view.term,
      placeholder: pick(TEXT.search, locale),
      allowClear: true,
      size: 'small',
      ariaLabel: TEXT.search,
    },
    events: { 'ui.change': { id: 'search' } },
  });
  if (rows.length === 0) {
    children.push(emptyNode(view, locale));
  } else {
    const chunks = [];
    for (let index = 0; index < rows.length; index += CHUNK_SIZE) {
      chunks.push({
        component: 'Box',
        props: { direction: 'column', gap: 0 },
        children: rows.slice(index, index + CHUNK_SIZE).map((query) => rowNode(query, locale)),
      });
    }
    children.push({ component: 'Box', props: { direction: 'column', gap: 0, style: LIST_STYLE, className: 'cn-list' }, children: chunks });
  }
  if (newer > 0) children.push(pager(`${pick(TEXT.showNewer, locale)} (${newer})`, 'show-newer'));
  return { component: 'Panel', props: { title: pick(TEXT.title, locale), icon: 'list' }, children };
}

async function render(ops) {
  await ops.ui.render({ root: buildTree(viewState(ops.page.sessionId), ops.page.locale) });
}

/** 重新读取当前会话的提问并重绘；读不到时显示空态，不让宿主移除视图。 */
async function refresh(ops) {
  const view = viewState(ops.page.sessionId);
  try {
    view.queries = await ops.conversation.queries();
    view.unavailable = false;
  } catch (error) {
    // 所在界面没有提供这项宿主能力（例如群聊工作区）。
    console.warn('[conversation-navigator] Cannot read the questions of the conversation:', error?.message ?? error);
    view.queries = [];
    view.unavailable = true;
  }
  await render(ops);
}

export function register(registrar) {
  registrar.view(VIEW_ID, { styleSheet: STYLE_SHEET });
  registrar.registerEventHandler('ui.ready', async (_event, ops) => {
    // 每次就绪都对应一次挂载：搜索词与页码不跨会话保留。
    const view = viewState(ops.page.sessionId);
    view.term = '';
    view.page = 0;
    await refresh(ops);
  }, { viewId: VIEW_ID });
  registrar.registerWsEventHandler(QUERIES_EVENT, (_frame, ops) => refresh(ops), { viewId: VIEW_ID });
  // 阅读位置变化：重新读取列表，宿主已在其中标出当前提问，对应那一行行尾的横线加长。
  registrar.registerWsEventHandler(CURRENT_QUERY_EVENT, (_frame, ops) => refresh(ops), { viewId: VIEW_ID });
  registrar.registerEventHandler('ui.change', ({ input }, ops) => {
    // 组合输入期间不重绘，避免打断输入法；提交后的完整文本才参与过滤。
    if (input.data.isComposing) return undefined;
    const view = viewState(ops.page.sessionId);
    view.term = input.data.value;
    view.page = 0;
    return render(ops);
  }, { actionId: 'search' });
  // 翻页而不是展开：行数不变，整棵树始终留在协议的节点预算内。
  registrar.registerEventHandler('ui.click', (_event, ops) => {
    viewState(ops.page.sessionId).page += 1;
    return render(ops);
  }, { actionId: 'show-earlier' });
  registrar.registerEventHandler('ui.click', (_event, ops) => {
    const view = viewState(ops.page.sessionId);
    view.page = Math.max(0, view.page - 1);
    return render(ops);
  }, { actionId: 'show-newer' });
  registrar.registerEventHandler('ui.click', async ({ input }, ops) => {
    let revealed = false;
    try {
      revealed = await ops.conversation.reveal(input.args.key);
    } catch (error) {
      console.warn('[conversation-navigator] Cannot reveal the question:', error?.message ?? error);
    }
    // 列表已过期（例如该提问不在当前会话）时重新读取。
    if (!revealed) await refresh(ops);
  }, { actionId: 'reveal' });
}
