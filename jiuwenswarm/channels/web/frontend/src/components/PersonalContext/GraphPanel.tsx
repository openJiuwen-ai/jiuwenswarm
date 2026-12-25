/**
 * PersonalContextGraphPanel — 上下文图谱子页。
 *
 * 复用 SkillGraphPanel 的布局内核（skillGraphLayout.ts 的纯函数），
 * 交互与绘制对齐 SkillGraphPanel：DPR 适配、拖拽平移、滚轮缩放、自动 fitView、
 * 节点渐变/高亮/暗化、边箭头、标签。
 * 数据走流式 personal_context.context.stream_graph / 非流式 search_pages / get_node。
 */

import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown, Loader2, RefreshCw, Search, X } from 'lucide-react';
import {
  computeConnectedComponents,
  seedPositions,
  stepSkillGraphLayout,
  COMPONENT_CENTER_ATTRACTION_STRENGTH,
  type LayoutEdge,
  type LayoutNode,
} from '../SkillGraphPanel/skillGraphLayout';
import { usePersonalContextStore } from '../../stores';
import { PersonalContextAgentUseSwitch } from './AgentUseSwitch';
import {
  type ContextEdge,
  type ContextNode,
  type ContextSearchResultItem,
  type ContextSourceDetail,
  isFetchStopTimeoutError,
  PROVIDER_LABEL_KEYS,
  pcApi,
} from '../../services/personalContextApi';
import { MarkdownRenderer } from '../MarkdownRenderer';
import { FilePreviewIcon } from '../ui/FilePreviewPanel/FilePreviewIcon';
import FolderAssetIcon from '../../assets/work-mode/folder.svg?react';
import FolderFoldAssetIcon from '../../assets/work-mode/folder-fold.svg?react';
import './GraphPanel.css';

interface PersonalContextGraphPanelProps {
  isConnected: boolean;
  isActive: boolean;
  onNavigateServices: () => void;
}

type Transform = { x: number; y: number; scale: number };

// 连线按类型分色：归属（contains，蓝色）更重要；提及（黄色）。默认态按层级逐级淡化。
const GRAPH_EDGE_BELONG = '#A6C6FA';
const GRAPH_EDGE_MENTION = '#F8DBA8';
const GRAPH_EDGE_BELONG_ACTIVE = '#4E82E0';
const GRAPH_EDGE_MENTION_ACTIVE = '#D9A94D';
const GRAPH_EDGE_DEPTH_STYLES = [
  { alpha: 0.55, arrowAlpha: 0.62, width: 1.1 },
  { alpha: 0.42, arrowAlpha: 0.48, width: 0.9 },
  { alpha: 0.34, arrowAlpha: 0.4, width: 0.8 },
  { alpha: 0.28, arrowAlpha: 0.34, width: 0.75 },
] as const;
const GRAPH_LABEL_DEFAULT = '#808080';
const GRAPH_LABEL_DIMMED = '#bdbdbd';
const GRAPH_LABEL_ACTIVE = '#191919';
// 高保真：未聚焦元素透明度 40%
const DIM_ALPHA = 0.4;
// 来源悬浮卡片最大宽度，用于贴边收口，避免超出视口右侧
const SOURCE_CARD_MAX_WIDTH = 340;

/** 层级边默认态样式：root→二级最清晰，之后每层减弱。 */
function graphEdgeIdleStyle(depth: number) {
  const level = Math.max(1, Math.min(GRAPH_EDGE_DEPTH_STYLES.length, depth - 1));
  return GRAPH_EDGE_DEPTH_STYLES[level - 1];
}

// 高保真节点多层光晕调色板（CSS background 多层 radial-gradient → Canvas 叠加）
type GlowLayer = { r: number; g: number; b: number; stops: Array<[number, number]> };
type NodePalette = { base: [number, number, number]; layers: GlowLayer[] };
// 一级节点（根）：紫色系
const PALETTE_ROOT: NodePalette = {
  base: [165, 172, 255],
  layers: [
    { r: 125, g: 133, b: 234, stops: [[0, 0], [0.48, 0.1], [0.74, 0.35], [1, 1]] },
    { r: 125, g: 133, b: 234, stops: [[0, 0], [0.69, 0], [0.89, 0.23], [1, 0.07]] },
    { r: 125, g: 133, b: 234, stops: [[0, 0], [0.69, 0], [0.89, 0.46], [1, 1]] },
  ],
};
// 文件夹节点：橙色系
const PALETTE_FOLDER: NodePalette = {
  base: [255, 150, 0],
  layers: [
    { r: 255, g: 211, b: 85, stops: [[0, 0], [0.48, 0.1], [0.75, 1], [1, 1]] },
    { r: 255, g: 211, b: 85, stops: [[0, 0], [0.69, 0], [0.89, 0.24], [1, 0.07]] },
    { r: 244, g: 194, b: 49, stops: [[0, 0], [0.70, 0], [0.89, 0.46], [1, 1]] },
  ],
};
// 文档节点：灰色系
const PALETTE_DOC: NodePalette = {
  base: [204, 204, 204],
  layers: [
    { r: 174, g: 174, b: 174, stops: [[0, 0], [0.48, 0.1], [0.74, 0.35], [1, 1]] },
    { r: 174, g: 174, b: 174, stops: [[0, 0], [0.69, 0], [0.89, 0.23], [1, 0.07]] },
    { r: 174, g: 174, b: 174, stops: [[0, 0], [0.69, 0], [0.89, 0.46], [1, 1]] },
  ],
};
function rgbaOf(layer: GlowLayer, alpha: number): string {
  return `rgba(${layer.r}, ${layer.g}, ${layer.b}, ${alpha})`;
}
/** 按高保真多层 radial-gradient 叠加绘制节点圆体。绘制顺序：base 实色 → layer3 → layer2 → layer1（顶）。 */
function paintGlowNode(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, palette: NodePalette) {
  const [br, bg, bb] = palette.base;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2);
  ctx.fillStyle = `rgba(${br}, ${bg}, ${bb}, 1)`;
  ctx.fill();
  for (let i = palette.layers.length - 1; i >= 0; i -= 1) {
    const layer = palette.layers[i];
    const grad = ctx.createRadialGradient(x, y, 0, x, y, r);
    for (const [off, a] of layer.stops) grad.addColorStop(off, rgbaOf(layer, a));
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.fill();
  }
}

function truncate(value: string, limit: number): string {
  return value.length > limit ? `${value.slice(0, limit - 1)}...` : value;
}

/** 取画布节点展示名：目录用 description.md 的标题，文档用文件名。 */
function nodeDisplayName(node: { kind?: string; label?: string; path?: string }): string {
  if (node.kind === 'directory') {
    return node.label?.trim() ?? '';
  }
  const raw = (node.path && node.path.trim()) || (node.label && node.label.trim()) || '';
  if (!raw) return '';
  const segs = raw.split(/[\\/]+/).map((s) => s.trim()).filter(Boolean);
  return segs.length ? segs[segs.length - 1] : '';
}

/** 按层级 + 节点数动态缩放节点半径。返回屏幕像素，绘制时按 transform.scale 反缩放，
 *  保证屏幕上节点大小恒定（此前按 world 坐标绘制会被 fitView 放大，导致“节点越少越大”）。
 *  层级越深越小；节点越多略小（单向衰减，符合“节点越多可以小一点”）。 */
function nodeRadius(depth: number, nodeCount: number): number {
  // 屏幕像素半径：根 ~17、二级 ~14、三级 ~11。
  const base = 20 - depth * 3;
  // 节点越多半径略小；上界 1 保证少节点图不放大到满值。
  const density = Math.max(0.6, Math.min(1, Math.sqrt(80 / Math.max(1, nodeCount))));
  return Math.max(4, base * density);
}

/** 由 contains 关系计算每个节点层级：根(depth=1)无父 contains 入边，子节点 = 父+1。 */
function computeDepthMap(nodes: LayoutNode[], edges: LayoutEdge[]): Map<string, number> {
  const childrenOf = new Map<string, string[]>();
  const hasParent = new Set<string>();
  edges.forEach((e) => {
    if (e.type === 'contains') {
      const arr = childrenOf.get(e.source) || [];
      arr.push(e.target);
      childrenOf.set(e.source, arr);
      hasParent.add(e.target);
    }
  });
  const depth = new Map<string, number>();
  // 根节点：无父 contains 入边
  const queue: string[] = [];
  nodes.forEach((n) => { if (!hasParent.has(n.id)) { depth.set(n.id, 1); queue.push(n.id); } });
  while (queue.length > 0) {
    const id = queue.shift()!;
    const d = depth.get(id) || 1;
    const kids = childrenOf.get(id);
    if (kids) {
      kids.forEach((c) => {
        if (!depth.has(c)) { depth.set(c, d + 1); queue.push(c); }
        else if ((depth.get(c) || 1) < d + 1) { depth.set(c, d + 1); queue.push(c); }
      });
    }
  }
  // 兜底：未覆盖节点默认 depth=1
  nodes.forEach((n) => { if (!depth.has(n.id)) depth.set(n.id, 1); });
  return depth;
}

/** 把 ContextNode/Edge 适配为布局内核需要的 LayoutNode/LayoutEdge。 */
function adaptGraph(nodes: ContextNode[], edges: ContextEdge[]) {
  const layoutNodes: LayoutNode[] = nodes.map((n) => ({
    id: n.id,
    x: 0,
    y: 0,
    vx: 0,
    vy: 0,
  }));
  const layoutEdges: LayoutEdge[] = edges.map((e) => ({
    source: e.source,
    target: e.target,
    type: e.kind,
  }));
  return { layoutNodes, layoutEdges };
}

/** 由 directory/document 节点的 path 构建文件树。 */
type TreeNode = {
  name: string;
  path: string;
  node?: ContextNode;
  children: TreeNode[];
};

function buildFileTree(nodes: ContextNode[]): TreeNode[] {
  const roots: TreeNode[] = [];
  const dirMap = new Map<string, TreeNode>();

  const ensureDir = (segs: string[]): TreeNode => {
    let cur = roots;
    let acc = '';
    let parent: TreeNode | null = null;
    for (let i = 0; i < segs.length; i++) {
      acc = i === 0 ? segs[i] : `${acc}/${segs[i]}`;
      let node = dirMap.get(acc);
      if (!node) {
        node = { name: segs[i], path: acc, children: [] };
        dirMap.set(acc, node);
        (parent ? parent.children : cur).push(node);
      }
      parent = node;
    }
    return parent as TreeNode;
  };

  // directory 节点本身就是各层级的 description.md；它作为文件叶子展示，同时由路径自动形成所在虚拟目录。
  const leaves = nodes.filter((n) => n.kind === 'directory' || n.kind === 'document' || n.kind === 'source');
  leaves
    .slice()
    .sort((a, b) => a.path.localeCompare(b.path))
    .forEach((n) => {
      const segs = n.path.split('/');
      const fileName = segs.pop()!;
      const parent = segs.length ? ensureDir(segs) : null;
      const leaf: TreeNode = { name: fileName, path: n.path, node: n, children: [] };
      (parent ? parent.children : roots).push(leaf);
    });

  // 同层级排序：description.md 最前，其次文件夹（无 node 的目录节点），同类按名称字典序
  const sortTreeNodes = (list: TreeNode[]): TreeNode[] => {
    list.sort((a, b) => {
      const aIsDescription = a.node?.kind === 'directory';
      const bIsDescription = b.node?.kind === 'directory';
      if (aIsDescription !== bIsDescription) return aIsDescription ? -1 : 1;
      const aIsDir = !a.node;
      const bIsDir = !b.node;
      if (aIsDir !== bIsDir) return aIsDir ? -1 : 1;
      return a.name.localeCompare(b.name);
    });
    list.forEach((n) => sortTreeNodes(n.children));
    return list;
  };

  return sortTreeNodes(roots);
}

/** 高亮 snippet 中的查询关键字，返回分段 + 命中次数。 */
function highlightSnippet(
  snippet: string,
  query: string,
): { segments: Array<{ text: string; match: boolean }>; count: number } {
  if (!query) return { segments: [{ text: snippet, match: false }], count: 0 };
  const lower = snippet.toLowerCase();
  const q = query.toLowerCase();
  const segments: Array<{ text: string; match: boolean }> = [];
  let count = 0;
  let lastIdx = 0;
  let idx = lower.indexOf(q);
  while (idx !== -1) {
    if (idx > lastIdx) segments.push({ text: snippet.slice(lastIdx, idx), match: false });
    segments.push({ text: snippet.slice(idx, idx + q.length), match: true });
    count += 1;
    lastIdx = idx + q.length;
    idx = lower.indexOf(q, lastIdx);
  }
  if (lastIdx < snippet.length) segments.push({ text: snippet.slice(lastIdx), match: false });
  return { segments, count };
}

/** 去掉 markdown 中的 HTML 注释（如 <!-- personal-context:navigation:start -->），详情页不展示。 */
function stripMarkdownComments(markdown: string): string {
  return markdown.replace(/<!--[\s\S]*?-->/g, '');
}

export function PersonalContextGraphPanel({
  isConnected,
  isActive,
  onNavigateServices,
}: PersonalContextGraphPanelProps) {
  const { t } = useTranslation();
  const { graph, loadingGraph, status, config, loadGraph, loadStatus } = usePersonalContextStore();
  const [query, setQuery] = useState('');
  const [treeCollapsed, setTreeCollapsed] = useState(false);
  const [treeExpanded, setTreeExpanded] = useState(true);
  const [treeToggleVersion, setTreeToggleVersion] = useState(0);
  const [searchResults, setSearchResults] = useState<ContextSearchResultItem[]>([]);
  const [searchLoading, setSearchLoading] = useState(false);
  const [expandedResults, setExpandedResults] = useState<Set<string>>(new Set());
  const [searchHits, setSearchHits] = useState<Set<string>>(new Set());
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [nodeDetail, setNodeDetail] = useState<{ markdown: string; title: string } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [nodeSources, setNodeSources] = useState<string[]>([]);
  const [sourceCard, setSourceCard] = useState<ContextSourceDetail | null>(null);
  const [sourceCardLoading, setSourceCardLoading] = useState(false);
  const [sourceHover, setSourceHover] = useState<{ x: number; y: number } | null>(null);
  const [collapsedDirs, setCollapsedDirs] = useState<Set<string>>(new Set());
  const [dismissedLastError, setDismissedLastError] = useState<string | null>(null);
  const collapsedDirsRef = useRef<Set<string>>(new Set());

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const nodesRef = useRef<LayoutNode[]>([]);
  const layoutEdgesRef = useRef<LayoutEdge[]>([]);
  const nodeByIdRef = useRef<Map<string, ContextNode>>(new Map());
  const transformRef = useRef<Transform>({ x: 0, y: 0, scale: 1 });
  const canvasSizeRef = useRef({ width: 0, height: 0 });
  const rafRef = useRef<number | null>(null);
  const dragRef = useRef({ active: false, moved: false, x: 0, y: 0 });
  const hoveredRef = useRef<string | null>(null);
  const collapseBadgeVisibleIdRef = useRef<string | null>(null);
  const collapseBadgeHideTimerRef = useRef<number | null>(null);
  const autoFitRequestRef = useRef(0);
  const autoFitCancelledRef = useRef(false);
  // 稳定回调：避免 GraphPanel 无关重渲染触发整棵文件树重渲染
  const handleTreeSelect = useCallback((id: string) => {
    autoFitCancelledRef.current = true;
    setSelectedNodeId(id);
  }, []);
  const layoutTicksRemainingRef = useRef(0);
  const transformInitializedRef = useRef(false);
  const [autoFitRequest, setAutoFitRequest] = useState(0);
  // 请求序号：丢弃过期请求的结果，避免快速切换时旧响应覆盖新状态（竞态）。
  const searchReqRef = useRef(0);
  const detailReqRef = useRef(0);
  const sourceReqRef = useRef(0);
  /** 当前悬浮的来源链接 id（避免 mousemove 频繁重复拉取）。 */
  const hoverSourceIdRef = useRef<string | null>(null);
  /** 延迟收起的定时器 id。 */
  const hideTimerRef = useRef<number | null>(null);
  const searchTimerRef = useRef<number | null>(null);

  // 同步 collapsedDirs → ref（draw 循环读取 ref 避免重建 RAF）
  useEffect(() => {
    collapsedDirsRef.current = collapsedDirs;
  }, [collapsedDirs]);

  useEffect(() => () => {
    if (collapseBadgeHideTimerRef.current !== null) {
      window.clearTimeout(collapseBadgeHideTimerRef.current);
      collapseBadgeHideTimerRef.current = null;
    }
  }, []);

  // 上下文是否就绪
  const contextReady = status?.context_ready === true || (graph?.context_ready ?? false);
  const runtimeState = status?.state ?? 'CREATED';
  const lastError = status?.last_error ?? null;
  const lastErrorSignature = lastError
    ? `${lastError.code}:${lastError.status}:${lastError.operation}:${lastError.message}`
    : null;
  const lastErrorText =
    lastError &&
      !isFetchStopTimeoutError(lastError) &&
      dismissedLastError !== lastErrorSignature
    ? lastError.message
    : null;
  const nodeCount = graph?.nodes.length ?? 0;
  const edgeCount = graph?.edges.length ?? 0;

  // 空态引导
  const hasRunningFetch = useMemo(() => {
    const progress = status?.fetch_run_progress ?? {};
    return Object.values(progress).some(
      (item) => item.run_state === 'running' || item.run_state === 'stopping',
    );
  }, [status]);
  const hasEnabledService = config.fetch_services.some((s) => s.enabled);
  const hasFetchServices = config.fetch_services.length > 0;
  const collectionEnabled = status?.collection_enabled === true;
  const emptyHintKey = hasRunningFetch
    ? 'personalContext.info.collecting'
    : !hasFetchServices
      ? 'personalContext.info.noServices'
      : !hasEnabledService
        ? 'personalContext.info.serviceDisabled'
        : !collectionEnabled
          ? 'personalContext.info.fetchingDisabled'
          : 'personalContext.info.noGraph';

  // 拉图
  const refresh = useCallback(() => {
    if (!isConnected) return;
    void loadGraph();
    void loadStatus();
  }, [isConnected, loadGraph, loadStatus]);

  // 进页拉一次 + 轮询：图未就绪时轮询。RUNNING 时 3s；FAILED 时降频 30s。
  const pollIntervalMs = contextReady
    ? null
    : runtimeState === 'FAILED' ? 30000 : 3000;
  useEffect(() => {
    if (!isConnected || !isActive) return;
    void refresh();
    const interval = pollIntervalMs == null ? null : window.setInterval(() => void refresh(), pollIntervalMs);
    return () => {
      if (interval != null) window.clearInterval(interval);
    };
  }, [isConnected, isActive, refresh, pollIntervalMs]);

  // 图数据变化 → 初始化布局
  useEffect(() => {
    if (!graph || graph.nodes.length === 0) {
      nodesRef.current = [];
      layoutEdgesRef.current = [];
      nodeByIdRef.current = new Map();
      return;
    }
    const { layoutNodes, layoutEdges } = adaptGraph(graph.nodes, graph.edges);
    nodesRef.current = layoutNodes;
    layoutEdgesRef.current = layoutEdges;
    nodeByIdRef.current = new Map(graph.nodes.map((n) => [n.id, n]));
    const canvas = canvasRef.current;
    if (canvas) {
      const rect = canvas.getBoundingClientRect();
      seedPositions(layoutNodes, rect.width || 900, rect.height || 600);
    }
    layoutTicksRemainingRef.current = 180;
    autoFitCancelledRef.current = false;
    autoFitRequestRef.current += 1;
    setAutoFitRequest(autoFitRequestRef.current);
  }, [graph]);

  // DPR + ResizeObserver 适配 canvas 尺寸（对齐 SkillGraphPanel）
  useEffect(() => {
    if (!isActive) return;
    const canvas = canvasRef.current;
    if (!canvas) return;

    const resizeCanvas = () => {
      const rect = canvas.getBoundingClientRect();
      const previousSize = canvasSizeRef.current;
      const becameVisible = (previousSize.width <= 0 || previousSize.height <= 0) && rect.width > 0 && rect.height > 0;
      const resized = Math.abs(previousSize.width - rect.width) > 2 || Math.abs(previousSize.height - rect.height) > 2;
      canvasSizeRef.current = { width: rect.width, height: rect.height };
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(rect.width * dpr));
      canvas.height = Math.max(1, Math.floor(rect.height * dpr));
      const ctx = canvas.getContext('2d');
      ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (!transformInitializedRef.current) {
        transformRef.current = { x: rect.width * 0.5, y: rect.height / 2, scale: 1 };
        transformInitializedRef.current = true;
      }
      if ((becameVisible || resized) && nodesRef.current.length > 0) {
        autoFitCancelledRef.current = false;
        autoFitRequestRef.current += 1;
        setAutoFitRequest(autoFitRequestRef.current);
      }
    };

    resizeCanvas();
    const observer = new ResizeObserver(resizeCanvas);
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [isActive]);

  const screenToWorld = useCallback((x: number, y: number) => ({
    x: (x - transformRef.current.x) / transformRef.current.scale,
    y: (y - transformRef.current.y) / transformRef.current.scale,
  }), []);

  const findNodeAt = useCallback((clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const point = screenToWorld(clientX - rect.left, clientY - rect.top);
    const nodes = nodesRef.current;
    const depthMap = computeDepthMap(nodes, layoutEdgesRef.current);
    for (let i = nodes.length - 1; i >= 0; i -= 1) {
      const n = nodes[i];
      const ctxNode = nodeByIdRef.current.get(n.id);
      if (!ctxNode) continue;
      const hit = (nodeRadius(depthMap.get(n.id) || 1, nodes.length) + 5) / transformRef.current.scale;
      if (Math.hypot(n.x - point.x, n.y - point.y) <= hit) return n;
    }
    return null;
  }, [screenToWorld]);

  // 命中目录节点右侧的 +/- 展开收起按钮（绘制位置见 draw 中 badgeR/bx/by）
  const findCollapseBadgeAt = useCallback((clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const point = screenToWorld(clientX - rect.left, clientY - rect.top);
    const nodes = nodesRef.current;
    const depthMap = computeDepthMap(nodes, layoutEdgesRef.current);
    const scale = transformRef.current.scale;
    for (let i = nodes.length - 1; i >= 0; i -= 1) {
      const n = nodes[i];
      const ctxNode = nodeByIdRef.current.get(n.id);
      if (!ctxNode || ctxNode.kind !== 'directory' || !ctxNode.has_children) continue;
      if (collapseBadgeVisibleIdRef.current !== n.id) continue;
      const radius = nodeRadius(depthMap.get(n.id) || 1, nodes.length) / scale;
      const displayRadius = n.id === selectedNodeId ? radius + 2 / scale : radius;
      const badgeR = Math.max(4, displayRadius * 0.42);
      const bx = n.x + displayRadius + badgeR + 2;
      const by = n.y;
      if (Math.hypot(bx - point.x, by - point.y) <= badgeR + 3 / scale) return n;
    }
    return null;
  }, [screenToWorld, selectedNodeId]);

  /** 展开按钮随节点 hover 出现；移出后保留 100ms，避免边缘移动导致闪烁。 */
  const setCollapseBadgeVisible = useCallback((nodeId: string | null) => {
    if (collapseBadgeHideTimerRef.current !== null) {
      window.clearTimeout(collapseBadgeHideTimerRef.current);
      collapseBadgeHideTimerRef.current = null;
    }
    if (nodeId) {
      collapseBadgeVisibleIdRef.current = nodeId;
      return;
    }
    collapseBadgeHideTimerRef.current = window.setTimeout(() => {
      collapseBadgeHideTimerRef.current = null;
      collapseBadgeVisibleIdRef.current = null;
    }, 100);
  }, []);

  const fitView = useCallback(() => {
    const canvas = canvasRef.current;
    const nodes = nodesRef.current;
    if (!canvas || nodes.length === 0) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const xs = nodes.map((n) => n.x);
    const ys = nodes.map((n) => n.y);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    const graphW = Math.max(1, maxX - minX);
    const graphH = Math.max(1, maxY - minY);
    const horizontalPadding = Math.min(80, rect.width * 0.2);
    const verticalPadding = Math.min(80, rect.height * 0.2);
    const scale = Math.max(
      0.18,
      Math.min(2.2, Math.min(
        Math.max(1, rect.width - horizontalPadding) / graphW,
        Math.max(1, rect.height - verticalPadding) / graphH,
      )),
    );
    transformRef.current = {
      scale,
      x: rect.width * 0.5 - ((minX + maxX) / 2) * scale,
      y: rect.height / 2 - ((minY + maxY) / 2) * scale,
    };
  }, []);

  // autoFit 延迟触发（等布局稳定）
  useEffect(() => {
    if (autoFitRequest === 0 || nodesRef.current.length === 0) return undefined;
    let firstFrame = 0;
    let settleTimer = 0;
    let finalTimer = 0;
    firstFrame = window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        if (!autoFitCancelledRef.current) fitView();
      });
    });
    settleTimer = window.setTimeout(() => {
      if (!autoFitCancelledRef.current) fitView();
    }, 320);
    finalTimer = window.setTimeout(() => {
      if (!autoFitCancelledRef.current) fitView();
    }, 900);
    return () => {
      if (firstFrame) window.cancelAnimationFrame(firstFrame);
      if (settleTimer) window.clearTimeout(settleTimer);
      if (finalTimer) window.clearTimeout(finalTimer);
    };
  }, [autoFitRequest, fitView]);

  // 详情面板开/关时画布宽度变化 → 重新居中（防抖 200ms）
  useEffect(() => {
    if (!isActive || nodesRef.current.length === 0) return undefined;
    const timer = window.setTimeout(() => {
      autoFitCancelledRef.current = false;
      fitView();
    }, 200);
    return () => window.clearTimeout(timer);
  }, [selectedNodeId, isActive, fitView]);

  const zoomAt = useCallback((factor: number, clientX?: number, clientY?: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const cx = clientX === undefined ? rect.width / 2 : clientX - rect.left;
    const cy = clientY === undefined ? rect.height / 2 : clientY - rect.top;
    const before = screenToWorld(cx, cy);
    const scale = Math.max(0.12, Math.min(4, transformRef.current.scale * factor));
    transformRef.current = {
      scale,
      x: cx - before.x * scale,
      y: cy - before.y * scale,
    };
  }, [screenToWorld]);

  // 布局 + 绘制循环
  useEffect(() => {
    if (!isActive) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const stepSimulation = () => {
      const nodes = nodesRef.current;
      const edges = layoutEdgesRef.current;
      if (nodes.length > 0 && layoutTicksRemainingRef.current > 0) {
        const width = canvas.clientWidth || 900;
        const height = canvas.clientHeight || 600;
        const components = computeConnectedComponents(nodes, edges);
        stepSkillGraphLayout(
          nodes,
          edges,
          width,
          height,
          components,
          COMPONENT_CENTER_ATTRACTION_STRENGTH,
        );
        layoutTicksRemainingRef.current -= 1;
      }
    };

    const draw = () => {
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      const pixelRatioX = canvas.width / Math.max(1, width);
      const pixelRatioY = canvas.height / Math.max(1, height);
      const transform = { ...transformRef.current };
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.setTransform(pixelRatioX, 0, 0, pixelRatioY, 0, 0);
      ctx.save();
      ctx.translate(transform.x, transform.y);
      ctx.scale(transform.scale, transform.scale);

      const nodes = nodesRef.current;
      const edges = layoutEdgesRef.current;
      const nodeMap = new Map(nodes.map((n) => [n.id, n]));
      const depthMap = computeDepthMap(nodes, edges);
      // 计算可见节点：收起的 directory 的子节点不绘制
      const collapsed = collapsedDirsRef.current;
      const containsMap = new Map<string, string[]>();
      edges.forEach((edge) => {
        if (edge.type === 'contains') {
          const arr = containsMap.get(edge.source) || [];
          arr.push(edge.target);
          containsMap.set(edge.source, arr);
        }
      });
      const allChildren = new Set<string>();
      containsMap.forEach((arr) => arr.forEach((id) => allChildren.add(id)));
      const visibleNodeIds = new Set<string>();
      const visVisited = new Set<string>();
      const visQueue: string[] = nodes.filter((n) => !allChildren.has(n.id)).map((n) => n.id);
      while (visQueue.length > 0) {
        const id = visQueue.shift()!;
        if (visVisited.has(id)) continue;
        visVisited.add(id);
        visibleNodeIds.add(id);
        const children = containsMap.get(id);
        if (children && !collapsed.has(id)) {
          children.forEach((c) => { if (!visVisited.has(c)) visQueue.push(c); });
        }
      }
      const drawableNodeIds = new Set(
        nodes.filter((n) => {
          if (!visibleNodeIds.has(n.id)) return false;
          const ctxNode = nodeByIdRef.current.get(n.id);
          if (!ctxNode) return false;
          const radius = nodeRadius(depthMap.get(n.id) || 1, nodes.length) + 2;
          const screenX = transform.x + n.x * transform.scale;
          const screenY = transform.y + n.y * transform.scale;
          return screenX - radius >= 0
            && screenX + radius <= width
            && screenY - radius >= 0
            && screenY + radius <= height;
        }).map((n) => n.id),
      );
      const selectedId = selectedNodeId;
      const hoveredId = hoveredRef.current;
      const focusId = selectedId || hoveredId;
      const relatedNodeIds = new Set<string>();
      if (focusId) {
        edges.forEach((edge) => {
          if (edge.source === focusId) relatedNodeIds.add(edge.target);
          if (edge.target === focusId) relatedNodeIds.add(edge.source);
        });
      }

      // 边 + 箭头
      edges.forEach((edge) => {
        if (!drawableNodeIds.has(edge.source) || !drawableNodeIds.has(edge.target)) return;
        const source = nodeMap.get(edge.source);
        const target = nodeMap.get(edge.target);
        if (!source || !target) return;
        const active = Boolean(focusId && (edge.source === focusId || edge.target === focusId));
        const isBelong = edge.type === 'contains';
        const idleStyle = graphEdgeIdleStyle(depthMap.get(edge.target) || 1);
        const edgeColor = isBelong ? GRAPH_EDGE_BELONG : GRAPH_EDGE_MENTION;
        ctx.strokeStyle = active ? (isBelong ? GRAPH_EDGE_BELONG_ACTIVE : GRAPH_EDGE_MENTION_ACTIVE) : edgeColor;
        ctx.globalAlpha = active ? 0.8 : focusId ? DIM_ALPHA : idleStyle.alpha;
        // 边线宽度用屏幕像素（默认按层级减弱、高亮 1.5px），反缩放避免少节点图 fitView 放大后变粗。
        ctx.lineWidth = (active ? 1.5 : idleStyle.width) / transform.scale;
        ctx.beginPath();
        ctx.moveTo(source.x, source.y);
        ctx.lineTo(target.x, target.y);
        ctx.stroke();
        ctx.globalAlpha = 1;

        const angle = Math.atan2(target.y - source.y, target.x - source.x);
        const ctxTarget = nodeByIdRef.current.get(edge.target);
        const radius = (ctxTarget ? nodeRadius(depthMap.get(edge.target) || 1, nodes.length) : 7) / transform.scale;
        const x = target.x - Math.cos(angle) * radius;
        const y = target.y - Math.sin(angle) * radius;
        // 箭头边长用屏幕像素（4px），反缩放保证不随 fitView 放大；比节点半径小一档，避免与节点体量相当。
        const arrowLen = 4 / transform.scale;
        ctx.globalAlpha = active ? 0.92 : focusId ? DIM_ALPHA : idleStyle.arrowAlpha;
        ctx.fillStyle = ctx.strokeStyle;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(x - Math.cos(angle - 0.5) * arrowLen, y - Math.sin(angle - 0.5) * arrowLen);
        ctx.lineTo(x - Math.cos(angle + 0.5) * arrowLen, y - Math.sin(angle + 0.5) * arrowLen);
        ctx.closePath();
        ctx.fill();
        ctx.globalAlpha = 1;
      });

      // 节点文件名（中间层）：先收集标签并绘制，再在其上绘制节点圆，确保图层顺序为 连线(底)→文件名(中)→节点(顶)
      const labels: Array<{ text: string; x: number; y: number; font: string; fillStyle: string; dimmed: boolean }> = [];
      nodes.forEach((n) => {
        if (!drawableNodeIds.has(n.id)) return;
        const ctxNode = nodeByIdRef.current.get(n.id);
        if (!ctxNode) return;
        const selected = selectedId === n.id;
        const hovered = hoveredId === n.id || collapseBadgeVisibleIdRef.current === n.id;
        const depth = depthMap.get(n.id) || 1;
        const radius = nodeRadius(depth, nodes.length);
        const focused = focusId === n.id;
        const highlighted = Boolean(focusId && (focused || relatedNodeIds.has(n.id)) && !selected);
        const dimmed = Boolean(focusId && !focused && !relatedNodeIds.has(n.id));
        const displayRadius = selected ? radius + 2 : radius;
        // 只显示根节点和二级节点的名称；三级及以下节点数量多、显示名称会让页面更乱，故不显示标签。
        const fileName = nodeDisplayName(ctxNode);
        if (fileName && depth <= 2) {
          labels.push({
            text: truncate(fileName, 26),
            x: transform.x + n.x * transform.scale,
            y: transform.y + n.y * transform.scale + displayRadius + 5,
            font: `${selected ? 700 : highlighted || hovered ? 600 : 400} ${selected ? 13 : 12}px Inter, system-ui, sans-serif`,
            fillStyle: dimmed
              ? GRAPH_LABEL_DIMMED
              : selected || highlighted || hovered
                ? GRAPH_LABEL_ACTIVE
                : GRAPH_LABEL_DEFAULT,
            dimmed,
          });
        }
      });

      // 标签（屏幕坐标，不缩放）— 中间层
      ctx.setTransform(pixelRatioX, 0, 0, pixelRatioY, 0, 0);
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      labels.forEach((label) => {
        ctx.globalAlpha = label.dimmed ? DIM_ALPHA : 1;
        ctx.font = label.font;
        ctx.fillStyle = label.fillStyle;
        ctx.fillText(label.text, label.x, label.y);
      });
      ctx.globalAlpha = 1;

      // 节点圆 + 展开收起标记（最上层）— 重新进入变换坐标系
      ctx.setTransform(pixelRatioX, 0, 0, pixelRatioY, 0, 0);
      ctx.translate(transform.x, transform.y);
      ctx.scale(transform.scale, transform.scale);
      nodes.forEach((n) => {
        if (!drawableNodeIds.has(n.id)) return;
        const ctxNode = nodeByIdRef.current.get(n.id);
        if (!ctxNode) return;
        const selected = selectedId === n.id;
        const hovered = hoveredId === n.id;
        const radius = nodeRadius(depthMap.get(n.id) || 1, nodes.length) / transform.scale;
        const focused = focusId === n.id;
        const highlighted = Boolean(focusId && (focused || relatedNodeIds.has(n.id)) && !selected);
        const dimmed = Boolean(focusId && !focused && !relatedNodeIds.has(n.id));
        const displayRadius = selected ? radius + 2 / transform.scale : radius;
        // 按节点角色选取高保真多层光晕调色板：根节点=紫，文件夹=橙，文档=灰
        const isRoot = !allChildren.has(n.id);
        const palette = isRoot
          ? PALETTE_ROOT
          : ctxNode.kind === 'directory'
            ? PALETTE_FOLDER
            : PALETTE_DOC;
        ctx.save();
        ctx.globalAlpha = dimmed ? DIM_ALPHA : 1;
        paintGlowNode(ctx, n.x, n.y, displayRadius, palette);
        if (selected) {
          ctx.strokeStyle = '#ffffff';
          ctx.lineWidth = 2.6;
          ctx.shadowColor = 'rgba(255, 136, 33, 0.32)';
          ctx.shadowBlur = 16;
          ctx.beginPath();
          ctx.arc(n.x, n.y, displayRadius, 0, Math.PI * 2);
          ctx.stroke();
        } else if (highlighted || hovered) {
          ctx.strokeStyle = '#ff8821';
          ctx.lineWidth = 1.8;
          ctx.beginPath();
          ctx.arc(n.x, n.y, displayRadius, 0, Math.PI * 2);
          ctx.stroke();
        } else {
          ctx.strokeStyle = 'rgba(255, 255, 255, 0.72)';
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.arc(n.x, n.y, displayRadius, 0, Math.PI * 2);
          ctx.stroke();
        }
        ctx.restore();
        ctx.globalAlpha = 1;
        // 绘制 +/- 展开收起标记（仅节点 hover 时显示）
        const shouldShowCollapseBadge = hoveredId === n.id
          || collapseBadgeVisibleIdRef.current === n.id;
        if (ctxNode.kind === 'directory' && ctxNode.has_children && shouldShowCollapseBadge) {
          const isCollapsed = collapsed.has(n.id);
          const badgeR = Math.max(4, displayRadius * 0.42);
          const bx = n.x + displayRadius + badgeR + 2;
          const by = n.y;
          ctx.save();
          ctx.fillStyle = '#000000';
          ctx.strokeStyle = isCollapsed ? '#ff8821' : '#33bcf2';
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.arc(bx, by, badgeR, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
          ctx.strokeStyle = isCollapsed ? '#ff8821' : '#33bcf2';
          ctx.lineWidth = 1.6;
          ctx.lineCap = 'round';
          const half = badgeR * 0.55;
          ctx.beginPath();
          ctx.moveTo(bx - half, by);
          ctx.lineTo(bx + half, by);
          ctx.stroke();
          if (isCollapsed) {
            ctx.beginPath();
            ctx.moveTo(bx, by - half);
            ctx.lineTo(bx, by + half);
            ctx.stroke();
          }
          ctx.restore();
        }
      });
      ctx.restore();
    };

    const tick = () => {
      stepSimulation();
      draw();
      rafRef.current = window.requestAnimationFrame(tick);
    };
    tick();
    return () => {
      if (rafRef.current != null) window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    };
  }, [isActive, selectedNodeId, collapsedDirs]);

  // 搜索：实际执行
  const doSearch = useCallback((q: string) => {
    if (!q) {
      setSearchResults([]);
      setSearchHits(new Set());
      setSearchLoading(false);
      return;
    }
    const reqId = ++searchReqRef.current;
    setSearchLoading(true);
    void pcApi.searchPages(q).then((res) => {
      if (reqId !== searchReqRef.current) return; // 已被更新的请求取代
      setSearchResults(res.results);
      setSearchHits(new Set(res.results.map((r) => r.node_id)));
      // 自动展开首个结果
      if (res.results.length > 0) {
        setExpandedResults(new Set([res.results[0].node_id]));
      }
    }).catch(() => {
      if (reqId !== searchReqRef.current) return;
      setSearchResults([]);
      setSearchHits(new Set());
    }).finally(() => {
      if (reqId !== searchReqRef.current) return;
      setSearchLoading(false);
    });
  }, []);

  // 输入变化 → 防抖自动触发
  useEffect(() => {
    const q = query.trim();
    if (searchTimerRef.current != null) window.clearTimeout(searchTimerRef.current);
    if (!q) {
      setSearchResults([]);
      setSearchHits(new Set());
      return;
    }
    searchTimerRef.current = window.setTimeout(() => doSearch(q), 300);
    return () => {
      if (searchTimerRef.current != null) window.clearTimeout(searchTimerRef.current);
    };
  }, [query, doSearch]);

  // 回车立即搜索
  const handleSearch = useCallback(() => {
    if (searchTimerRef.current != null) window.clearTimeout(searchTimerRef.current);
    doSearch(query.trim());
  }, [query, doSearch]);

  // 详情面板 markdown 链接点击 → 解析相对 href 为节点路径，定位文件树 + 图谱节点
  const handleDetailLinkClick = useCallback((href: string, event: React.MouseEvent<HTMLAnchorElement>): boolean => {
    if (!selectedNodeId || href.startsWith('#') || /^https?:/i.test(href)) {
      return false; // 锚点或外部 http 链接，走默认行为
    }

    // source 链接（../source-meta/src_xxx.md）由 hover 悬浮卡片处理，点击仅阻止默认导航。
    const currentNode = nodeByIdRef.current.get(selectedNodeId);
    if (!currentNode) {
      event.preventDefault();
      return true;
    }

    // href 里的非 ASCII 文件名（如 FluxMem记忆连接论.md）会被 react-markdown 做 percent-encode
    // （FluxMem%E8%AE%B0...md），而 node.path 是原始 UTF-8 文本，直接比对会落空。
    // 这里先剥离 #fragment / ?query，再 decode，与后端 _graph_target 的 urlsplit+unquote 对齐。
    let raw = href;
    const hashIndex = raw.indexOf('#');
    if (hashIndex >= 0) raw = raw.slice(0, hashIndex);
    const queryIndex = raw.indexOf('?');
    if (queryIndex >= 0) raw = raw.slice(0, queryIndex);
    let decoded = raw;
    try {
      decoded = decodeURIComponent(raw);
    } catch {
      decoded = raw;
    }

    // 解析相对路径：currentNode.path 是相对 context_root 的 posix 路径，
    // decoded 是相对当前页面所在目录的 markdown 相对路径（可能含 ../）。
    const currentDir = currentNode.path.includes('/')
      ? currentNode.path.slice(0, currentNode.path.lastIndexOf('/'))
      : '';
    const segments = (currentDir ? `${currentDir}/${decoded}` : decoded).split('/');
    const resolved: string[] = [];
    for (const seg of segments) {
      if (seg === '' || seg === '.') continue;
      if (seg === '..') { resolved.pop(); continue; }
      resolved.push(seg);
    }
    const targetPath = resolved.join('/');

    // 在所有节点里按 path 匹配
    let matched: string | null = null;
    for (const node of nodeByIdRef.current.values()) {
      if (node.path === targetPath) {
        matched = node.id;
        break;
      }
    }
    // 相对链接一律阻止浏览器默认导航，SPA 内绝不允许整页刷新。
    // 匹配到节点则切换；匹配不到（如目标超出当前图深度）也静默忽略，绝不刷新。
    event.preventDefault();
    if (matched) {
      autoFitCancelledRef.current = true;
      setSelectedNodeId(matched);
    }
    return true;
  }, [selectedNodeId]);

  const cancelHide = useCallback(() => {
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
  }, []);

  // 来源链接悬浮：鼠标移到 [来源N] 锚点上，在光标下方浮出来源详情卡片（替代原先固定在详情顶部的卡片）。
  const showSourceCard = useCallback((sourceId: string, x: number, y: number) => {
    cancelHide();
    setSourceHover({ x, y });
    if (hoverSourceIdRef.current === sourceId) return; // 同一来源已在加载/已显示，仅更新位置
    hoverSourceIdRef.current = sourceId;
    const reqId = ++sourceReqRef.current;
    setSourceCardLoading(true);
    setSourceCard(null);
    void pcApi.getSource(sourceId)
      .then((sd) => {
        if (reqId !== sourceReqRef.current) return;
        setSourceCard(sd);
      })
      .catch(() => {
        if (reqId !== sourceReqRef.current) return;
        setSourceCard(null);
      })
      .finally(() => {
        if (reqId !== sourceReqRef.current) return;
        setSourceCardLoading(false);
      });
  }, [cancelHide]);

  const hideSourceCard = useCallback(() => {
    if (hoverSourceIdRef.current === null) return; // 无悬浮卡片，跳过
    hoverSourceIdRef.current = null;
    sourceReqRef.current += 1; // 使在途请求作废
    setSourceHover(null);
    setSourceCard(null);
    setSourceCardLoading(false);
  }, []);

  // 延迟收起：给鼠标从锚点移到悬浮卡片留出过渡时间，避免一离开锚点就消失。
  const scheduleHide = useCallback(() => {
    cancelHide();
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null;
      hideSourceCard();
    }, 100);
  }, [cancelHide, hideSourceCard]);

  // markdown 区 mousemove：命中的锚点若是来源链接则悬浮，否则延迟收起。
  const handleMarkdownMouseMove = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
    const link = (event.target as HTMLElement).closest('a[href]') as HTMLAnchorElement | null;
    if (!link) { scheduleHide(); return; }
    const href = link.getAttribute('href') ?? '';
    const srcMatch = href.match(/source-meta\/?(src_[a-f0-9]+)\.md/);
    if (!srcMatch) { scheduleHide(); return; }
    showSourceCard(srcMatch[1], event.clientX, event.clientY);
  }, [showSourceCard, scheduleHide]);

  const handleMarkdownMouseLeave = useCallback(() => {
    scheduleHide();
  }, [scheduleHide]);

  // 悬浮卡片自身可交互：移入保持显示（取消延迟收起），移出延迟收起。
  const handlePopoverMouseEnter = useCallback(() => {
    cancelHide();
  }, [cancelHide]);

  const handlePopoverMouseLeave = useCallback(() => {
    scheduleHide();
  }, [scheduleHide]);

  // 选中节点 → 拉详情 + 解析采集来源
  useEffect(() => {
    if (!selectedNodeId) {
      setNodeDetail(null);
      setNodeSources([]);
      setSourceCard(null);
      return;
    }
    const reqId = ++detailReqRef.current;
    setDetailLoading(true);
    setNodeSources([]);
    void pcApi.getNode(selectedNodeId)
      .then((d) => {
        if (reqId !== detailReqRef.current) return;
        setNodeDetail({ markdown: stripMarkdownComments(d.markdown), title: d.title });
        // 解析 markdown 中的 [来源N](../source-meta/src_xxx.md) 链接，拉取来源详情
        const sourceIds: string[] = [];
        const re = /\]\(\.\.\/source-meta\/(src_[a-f0-9]+)\.md\)/g;
        let m;
        while ((m = re.exec(d.markdown)) !== null) {
          if (!sourceIds.includes(m[1])) sourceIds.push(m[1]);
        }
        if (sourceIds.length === 0) return;
        // 并发拉取前 8 个来源的 provider
        Promise.all(sourceIds.slice(0, 8).map((sid) => pcApi.getSource(sid).catch(() => null)))
          .then((details) => {
            if (reqId !== detailReqRef.current) return;
            const labels = new Set<string>();
            details.forEach((sd) => {
              if (!sd?.provider) return;
              const key = PROVIDER_LABEL_KEYS[sd.provider as keyof typeof PROVIDER_LABEL_KEYS];
              if (key) labels.add(t(key));
            });
            setNodeSources(Array.from(labels));
          });
      })
      .catch(() => {
        if (reqId !== detailReqRef.current) return;
        setNodeDetail(null);
      })
      .finally(() => {
        if (reqId !== detailReqRef.current) return;
        setDetailLoading(false);
      });
  }, [selectedNodeId, t]);

  const fileTree = useMemo(() => {
    if (!graph) return [];
    return buildFileTree(graph.nodes);
  }, [graph]);

  // 选中节点的路径 + 其祖先目录路径（用于目录树自动展开 + 自动跳转）
  const selectedNodePath = useMemo(() => {
    if (!selectedNodeId || !graph) return null;
    return graph.nodes.find((n) => n.id === selectedNodeId)?.path ?? null;
  }, [selectedNodeId, graph]);

  const selectedAncestorPaths = useMemo(() => {
    if (!selectedNodePath) return new Set<string>();
    const segs = selectedNodePath.split('/');
    const set = new Set<string>();
    let acc = '';
    for (let i = 0; i < segs.length - 1; i += 1) {
      acc = acc ? `${acc}/${segs[i]}` : segs[i];
      set.add(acc);
    }
    return set;
  }, [selectedNodePath]);

  // 目录树容器 ref（选中节点后滚动到对应行）
  const treeContentRef = useRef<HTMLDivElement | null>(null);

  // 选中节点变化 → 目录树滚动到对应 markdown 文档行（自动跳转）
  useEffect(() => {
    if (!selectedNodeId) return;
    const root = treeContentRef.current;
    if (!root) return;
    const el = root.querySelector(`[data-node-id="${CSS.escape(selectedNodeId)}"]`);
    el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [selectedNodeId]);

  // 切换目录节点展开/收起
  const toggleDirCollapse = useCallback((nodeId: string) => {
    setCollapsedDirs((prev) => {
      const next = new Set(prev);
      if (next.has(nodeId)) next.delete(nodeId);
      else next.add(nodeId);
      return next;
    });
  }, []);

  // canvas 交互
  const handlePointerDown = useCallback((event: React.PointerEvent<HTMLCanvasElement>) => {
    dragRef.current = { active: true, moved: false, x: event.clientX, y: event.clientY };
    event.currentTarget.style.cursor = 'grabbing';
    event.currentTarget.setPointerCapture(event.pointerId);
  }, []);

  const handlePointerMove = useCallback((event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    const found = findNodeAt(event.clientX, event.clientY);
    const badge = findCollapseBadgeAt(event.clientX, event.clientY);
    hoveredRef.current = found ? found.id : null;
    if (badge) setCollapseBadgeVisible(badge.id);
    else if (found) {
      const ctxNode = nodeByIdRef.current.get(found.id);
      setCollapseBadgeVisible(
        ctxNode?.kind === 'directory' && ctxNode.has_children ? found.id : null,
      );
    } else {
      setCollapseBadgeVisible(null);
    }
    // 光标：拖动中 grabbing；悬停节点/按钮 pointer；空白处 grab
    event.currentTarget.style.cursor = (drag.active && drag.moved)
      ? 'grabbing'
      : (found || badge) ? 'pointer' : 'grab';
    if (drag.active) {
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 2) drag.moved = true;
      transformRef.current.x += dx;
      transformRef.current.y += dy;
      drag.x = event.clientX;
      drag.y = event.clientY;
    }
  }, [findNodeAt, findCollapseBadgeAt, setCollapseBadgeVisible]);

  const handlePointerLeave = useCallback(() => {
    hoveredRef.current = null;
    dragRef.current.active = false;
    setCollapseBadgeVisible(null);
    if (canvasRef.current) canvasRef.current.style.cursor = 'grab';
  }, [setCollapseBadgeVisible]);

  const handlePointerUp = useCallback((event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    const canvas = event.currentTarget;
    if (!drag.moved) {
      // 优先命中目录节点右侧的 +/- 展开收起按钮 → 只切换展开/收起
      const badgeNode = findCollapseBadgeAt(event.clientX, event.clientY);
      if (badgeNode) {
        toggleDirCollapse(badgeNode.id);
        canvas.style.cursor = 'pointer';
        dragRef.current = { active: false, moved: false, x: 0, y: 0 };
        canvas.releasePointerCapture(event.pointerId);
        return;
      }
      // 其次命中节点本体 → 选中（打开详情），不再切换展开/收起
      const found = findNodeAt(event.clientX, event.clientY);
      if (found) {
        autoFitCancelledRef.current = true;
        setSelectedNodeId(found.id);
        canvas.style.cursor = 'pointer';
      } else {
        setSelectedNodeId(null);
        canvas.style.cursor = 'grab';
      }
    } else {
      canvas.style.cursor = 'grab';
    }
    dragRef.current = { active: false, moved: false, x: 0, y: 0 };
    canvas.releasePointerCapture(event.pointerId);
  }, [findNodeAt, findCollapseBadgeAt, toggleDirCollapse]);

  const handleWheel = useCallback((event: React.WheelEvent<HTMLCanvasElement>) => {
    event.preventDefault();
    zoomAt(event.deltaY > 0 ? 0.9 : 1.1, event.clientX, event.clientY);
  }, [zoomAt]);

  const toggleResultExpand = useCallback((nodeId: string) => {
    setExpandedResults((prev) => {
      const next = new Set(prev);
      if (next.has(nodeId)) next.delete(nodeId);
      else next.add(nodeId);
      return next;
    });
  }, []);

  const hasQuery = query.trim().length > 0;
  return (
    <div className="pc-graph" data-testid="personal-context-graph">
      <div className="pc-graph__toolbar">
        <div className="pc-graph__toolbar-info">
          <h2 className="pc-graph__toolbar-title">{t('personalContext.info.graphTitle')}</h2>
          <p className="pc-graph__toolbar-subtitle">{t('personalContext.info.graphSubtitle')}</p>
        </div>
        <div className="pc-graph__actions">
          {(config.master_enabled ?? (config.collection_enabled || config.agent_use_enabled)) && (
            <label className="pc-graph__agent-use" data-testid="personal-context-graph-agent-use">
              <span data-testid="personal-context-graph-agent-use-label">{t('settingsPanel.fields.agent_use_enabled.title')}</span>
              <PersonalContextAgentUseSwitch
                isConnected={isConnected}
                testId="personal-context-graph-agent-use-switch"
              />
            </label>
          )}
          <button
            type="button"
            className="pc-graph__refresh"
            onClick={refresh}
            disabled={loadingGraph || !isConnected}
            title={t('personalContext.info.refresh')}
          >
            {loadingGraph ? <Loader2 className="spin" size={16} /> : <RefreshCw size={16} />}
            <span>{t('personalContext.info.refresh')}</span>
          </button>
          <button
            type="button"
            className="pc-graph__add"
            onClick={onNavigateServices}
          >
            <span>{t('personalContext.info.addKnowledge')}</span>
          </button>
        </div>
      </div>

      {lastErrorText && (
        <div className="pc-graph__error pc-graph__error--dismissible" role="alert">
          <span>
            {t('personalContext.info.publishFailed')}: {lastErrorText}
          </span>
          <button
            type="button"
            className="pc-graph__error-close"
            aria-label={t('common.close')}
            onClick={() => setDismissedLastError(lastErrorSignature)}
          >
            <X size={14} />
          </button>
        </div>
      )}

      <div className="pc-graph__main">
        {/* 左侧栏：固定头部（页签 + 搜索）+ 滚动内容（文件树/搜索结果） */}
        <aside className={`pc-graph__tree${treeCollapsed ? ' pc-graph__tree--collapsed' : ''}`}>
          <div className="pc-graph__tree-header">
            <div className="pc-graph__tabs">
              <span className="pc-graph__tab">
                {t('personalContext.info.tabNodes')}
                <span className="pc-graph__tab-count">{nodeCount}</span>
              </span>
              <span className="pc-graph__tab">
                {t('personalContext.info.tabEdges')}
                <span className="pc-graph__tab-count">{edgeCount}</span>
              </span>
              <button
                type="button"
                className="pc-graph__tree-collapse"
                onClick={() => setTreeCollapsed((v) => !v)}
                aria-label={treeCollapsed ? 'expand' : 'collapse'}
              >
                <ChevronDown
                  size={16}
                  className={`pc-graph__tree-collapse-icon${treeCollapsed ? '' : ' pc-graph__tree-collapse-icon--expanded'}`}
                />
              </button>
            </div>

            <div className="pc-graph__search">
              <Search size={16} />
              <input
                className="pc-graph__search-input"
                placeholder={t('personalContext.info.searchPlaceholder')}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') handleSearch(); }}
              />
              {hasQuery && (
                <button
                  type="button"
                  className="pc-graph__search-clear"
                  onClick={() => { setQuery(''); setSearchResults([]); setSearchHits(new Set()); }}
                  aria-label="clear"
                >
                  <X size={14} />
                </button>
              )}
              {searchLoading && <Loader2 className="spin" size={14} />}
            </div>
          </div>

          {!treeCollapsed && (
          <>
          {fileTree.length > 0 && !hasQuery && (
            <div className="pc-graph__tree-toggle-all">
              <button
                type="button"
                className="pc-graph__tree-toggle-all-btn"
                onClick={() => {
                  setTreeExpanded((v) => !v);
                  setTreeToggleVersion((v) => v + 1);
                }}
              >
                {t(treeExpanded ? 'personalContext.info.collapseTree' : 'personalContext.info.expandTree')}
              </button>
            </div>
          )}
          <div className="pc-graph__tree-content" ref={treeContentRef}>
            {hasQuery ? (
              <>
                <div className="pc-graph__search-meta">
                  <span className="pc-graph__search-count">
                    {searchResults.length}{t('personalContext.info.resultUnit')}
                  </span>
                </div>
                {searchResults.length > 0 && (
                  <div className="pc-graph__search-list">
                    {searchResults.map((r) => {
                      const expanded = expandedResults.has(r.node_id);
                      const { segments, count } = highlightSnippet(r.snippet, query.trim());
                      return (
                        <div key={r.node_id} className="pc-graph__search-card">
                          <button
                            type="button"
                            className="pc-graph__search-card-head"
                            onClick={() => toggleResultExpand(r.node_id)}
                          >
                            <ChevronDown
                              size={16}
                              className={expanded ? 'pc-graph__chevron--open' : 'pc-graph__chevron--closed'}
                            />
                            <span className="pc-graph__search-card-title">{r.title}</span>
                            {count > 0 && <span className="pc-graph__search-card-count">{count}</span>}
                          </button>
                          {expanded && (
                            <div
                              className="pc-graph__search-card-body"
                              onClick={() => {
                                autoFitCancelledRef.current = true;
                                setSelectedNodeId(r.node_id);
                              }}
                            >
                              {segments.map((seg, i) => (
                                seg.match
                                  ? <mark key={i} className="pc-graph__search-hit">{seg.text}</mark>
                                  : <span key={i}>{seg.text}</span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            ) : (
              fileTree.length === 0 ? (
                <div className="pc-graph__empty">{t(emptyHintKey)}</div>
              ) : (
                <FileTree
                  nodes={fileTree}
                  hits={searchHits}
                  onSelect={handleTreeSelect}
                  selectedId={selectedNodeId}
                  selectedAncestorPaths={selectedAncestorPaths}
                  initialExpanded={treeExpanded}
                  key={treeToggleVersion}
                />
              )
            )}
          </div>
          </>
          )}
        </aside>

        {/* 图谱 canvas */}
        <div className="pc-graph__canvas-wrap">
          <canvas
            ref={canvasRef}
            className="pc-graph__canvas"
            tabIndex={-1}
            onPointerDown={handlePointerDown}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerLeave={handlePointerLeave}
            onWheel={handleWheel}
          />
          {!contextReady && nodeCount === 0 && (
            <div
              className="pc-graph__empty pc-graph__empty--overlay"
              data-testid="personal-context-graph-empty-hint-canvas"
            >
              {t(emptyHintKey)}
            </div>
          )}
        </div>

        {/* 节点详情：节点名称 + 采集来源 + 详细内容 */}
        {selectedNodeId && (
          <aside className="pc-graph__detail">
            <button className="pc-graph__detail-close" onClick={() => setSelectedNodeId(null)} aria-label="close">
              <X size={16} />
            </button>
            <h3 className="pc-graph__detail-name">{nodeDetail?.title ?? selectedNodeId}</h3>
            {nodeSources.length > 0 && (
              <div className="pc-graph__detail-sources">
                {nodeSources.map((s) => (
                  <span key={s} className="pc-graph__detail-source">{s}</span>
                ))}
              </div>
            )}
            <div className="pc-graph__detail-divider" />
            {detailLoading ? (
              <Loader2 className="spin pc-graph__detail-loading" size={16} />
            ) : nodeDetail ? (
              <div className="pc-graph__detail-content">
                <div
                  className="pc-graph__markdown-zone"
                  onMouseMove={handleMarkdownMouseMove}
                  onMouseLeave={handleMarkdownMouseLeave}
                >
                  <MarkdownRenderer className="prose prose-sm max-w-none pc-graph__markdown" content={nodeDetail.markdown} onLinkClick={handleDetailLinkClick} />
                </div>
              </div>
            ) : (
              <div className="pc-graph__empty">—</div>
            )}
          </aside>
        )}

        {sourceHover && (
          <div
            className="pc-graph__source-popover"
            onMouseEnter={handlePopoverMouseEnter}
            onMouseLeave={handlePopoverMouseLeave}
            style={{
              left: Math.max(8, Math.min(sourceHover.x, window.innerWidth - SOURCE_CARD_MAX_WIDTH - 16)),
              top: sourceHover.y + 14,
            }}
          >
            {sourceCardLoading ? (
              <div className="pc-graph__source-popover-loading">
                <Loader2 className="spin" size={14} />
              </div>
            ) : sourceCard ? (
              <div className="pc-graph__source-card">
                <div className="pc-graph__source-head">
                  <span className="pc-graph__source-badge">{t('personalContext.info.sourceBadge')}</span>
                </div>
                <div className="pc-graph__source-title">{sourceCard.title}</div>
                <dl className="pc-graph__source-meta">
                  <div>
                    <dt>{t('personalContext.info.sourceProvider')}</dt>
                    <dd>{(() => { const k = PROVIDER_LABEL_KEYS[sourceCard.provider as keyof typeof PROVIDER_LABEL_KEYS]; return k ? t(k) : sourceCard.provider; })()}</dd>
                  </div>
                  <div>
                    <dt>{t('personalContext.info.sourceType')}</dt>
                    <dd>{sourceCard.source_type}</dd>
                  </div>
                  <div>
                    <dt>{t('personalContext.info.sourceLocator')}</dt>
                    <dd>
                      {sourceCard.locator ? (
                        <a className="pc-graph__source-link" href={sourceCard.locator} target="_blank" rel="noopener noreferrer">{sourceCard.locator}</a>
                      ) : '—'}
                    </dd>
                  </div>
                  <div>
                    <dt>{t('personalContext.info.sourceFirstSeen')}</dt>
                    <dd>{sourceCard.first_seen || '—'}</dd>
                  </div>
                </dl>
              </div>
            ) : null}
          </div>
        )}

        {/* 图例：主区域底部居中，根节点/目录/Markdown 文档/关系 */}
        {nodeCount > 0 && (
          <div className="pc-graph__legend" data-testid="personal-context-graph-legend">
            <div className="pc-graph__legend-item">
              <span className="pc-graph__legend-node pc-graph__legend-node--root" />
              <span className="pc-graph__legend-text">{t('personalContext.info.legendRoot')}</span>
            </div>
            <div className="pc-graph__legend-item">
              <span className="pc-graph__legend-node pc-graph__legend-node--folder" />
              <span className="pc-graph__legend-text">{t('personalContext.info.legendFolder')}</span>
            </div>
            <div className="pc-graph__legend-item">
              <span className="pc-graph__legend-node pc-graph__legend-node--doc" />
              <span className="pc-graph__legend-text">{t('personalContext.info.legendDoc')}</span>
            </div>
            <div className="pc-graph__legend-item">
              <span className="pc-graph__legend-edge" />
              <span className="pc-graph__legend-text">{t('personalContext.info.legendEdge')}</span>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** 文件树渲染（递归，可折叠）。 */
function FileTreeInner({
  nodes,
  hits,
  onSelect,
  selectedId,
  selectedAncestorPaths,
  initialExpanded = true,
  depth = 0,
}: {
  nodes: TreeNode[];
  hits: Set<string>;
  onSelect: (id: string) => void;
  selectedId: string | null;
  selectedAncestorPaths: Set<string>;
  initialExpanded?: boolean;
  depth?: number;
}) {
  return (
    <ul className="pc-graph__tree-list" style={{ paddingLeft: depth > 0 ? 24 : 0 }}>
      {nodes.map((n) => {
        const nodeId = n.node?.id;
        const isHit = nodeId ? (hits.size > 0 && hits.has(nodeId)) : false;
        const isSelected = nodeId === selectedId;
        return (
          <li key={n.path} className="pc-graph__tree-item">
            {n.node ? (
              <button
                type="button"
                className={`pc-graph__tree-row${isSelected ? ' pc-graph__tree-row--active' : ''}${isHit ? ' pc-graph__tree-row--hit' : ''}`}
                data-node-id={nodeId}
                onClick={() => nodeId && onSelect(nodeId)}
              >
                <span className="pc-graph__tree-icon">
                  <FilePreviewIcon fileName={n.name} size={12} />
                </span>
                <span className="pc-graph__tree-name">{n.name}</span>
              </button>
            ) : (
              <FolderRow name={n.name} isHit={isHit} isAncestor={selectedAncestorPaths.has(n.path)} initialExpanded={initialExpanded}>
                {n.children.length > 0 && (
                  <FileTree nodes={n.children} hits={hits} onSelect={onSelect} selectedId={selectedId} selectedAncestorPaths={selectedAncestorPaths} initialExpanded={initialExpanded} depth={depth + 1} />
                )}
              </FolderRow>
            )}
          </li>
        );
      })}
    </ul>
  );
}

const FileTree = memo(FileTreeInner);

/** 文件夹行：文件夹图标 + 名称 + 右侧收起按钮（可折叠）。 */
function FolderRowInner({
  name,
  isHit,
  isAncestor,
  initialExpanded,
  children,
}: {
  name: string;
  isHit: boolean;
  isAncestor: boolean;
  initialExpanded: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(initialExpanded);
  // 选中节点在该目录内时强制展开，保证目录树自动跳转可见
  const isOpen = open || isAncestor;
  return (
    <>
      <div
        className={`pc-graph__tree-row pc-graph__tree-row--dir${isHit ? ' pc-graph__tree-row--hit' : ''}`}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="pc-graph__tree-icon">
          {isOpen ? <FolderFoldAssetIcon width={12} height={12} /> : <FolderAssetIcon width={12} height={12} />}
        </span>
        <span className="pc-graph__tree-name">{name}</span>
        <span className="pc-graph__tree-toggle">
          <CollapseIcon open={isOpen} />
        </span>
      </div>
      {isOpen && children}
    </>
  );
}

const FolderRow = memo(FolderRowInner);

function CollapseIcon({ open }: { open: boolean }) {
  return (
    <svg width="16" height="16" viewBox="0 0 12 12" fill="none" xmlns="http://www.w3.org/2000/svg" style={{ transform: open ? 'rotate(0deg)' : 'rotate(-90deg)', transition: 'transform 0.15s ease' }}>
      <path d="M3 4.5L6 7.5L9 4.5" stroke="#808080" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
