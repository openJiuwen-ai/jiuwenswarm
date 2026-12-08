/**
 * RSI 右侧实验详情：Header（名称/Tag/操作按钮）+ 主展示框。
 * PRESENTATION 走 PresentationWorkbench；其余保持 ResultSummary + 过程树画布。
 * 详情数据来自 rsiStore，按 selectedTaskId 取。组件挂载时自动拉取详情。
 */
import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useRsiStore } from '../rsiStore';
import { visibleRsiTree } from '../rsiPresentation';
import { RsiDetailHeader } from './RsiDetailHeader';
import { RsiResultSummary } from './RsiResultSummary';
import { RsiCanvasArea } from './RsiCanvasArea';
import { PptAnalysisDialog } from './PptAnalysisDialog';
import { ConfigInfoDialog } from './ConfigInfoDialog';
import { RsiArtifactDetailDialog } from './RsiArtifactDetailDialog';
import { PresentationWorkbench } from './presentation/PresentationWorkbench';
import type { RsiArtifactSource } from '../rsiArtifactFiles';

export function RsiDetail() {
  const { t } = useTranslation();
  const selectedTaskId = useRsiStore((s) => s.selectedTaskId);
  const detail = useRsiStore((s) => (s.selectedTaskId ? s.detail[s.selectedTaskId] : undefined));
  const detailLoading = useRsiStore((s) => s.detailLoading);
  const refreshDetail = useRsiStore((s) => s.refreshDetail);
  const list = useRsiStore((s) => s.list);
  const liveProgress = useRsiStore((s) =>
    s.selectedTaskId ? s.detail[s.selectedTaskId]?.liveProgress : null,
  );

  const [analysisTaskId, setAnalysisTaskId] = useState<string | null>(null);
  const [configOpen, setConfigOpen] = useState(false);
  const [artifactSource, setArtifactSource] = useState<RsiArtifactSource | null>(null);
  const [artifactTitle, setArtifactTitle] = useState('RSI 产物');
  // 演示文稿：Brief/大纲/内容阶段先藏优化结果条；进入「优化」步骤后再显示。
  const [pptOptimizeReady, setPptOptimizeReady] = useState(false);

  useEffect(() => {
    setPptOptimizeReady(false);
  }, [selectedTaskId]);

  const handlePptArtifactReadyChange = useCallback((ready: boolean) => {
    setPptOptimizeReady(ready);
  }, []);

  useEffect(() => {
    if (selectedTaskId) void refreshDetail(selectedTaskId);
  }, [selectedTaskId, refreshDetail]);

  useEffect(() => {
    if (!selectedTaskId) return;
    const status = detail?.task?.status;
    if (status !== 'CREATED' && status !== 'QUEUED' && status !== 'RUNNING') return;
    let cancelled = false;
    let timer: number;
    const poll = async () => {
      try {
        await refreshDetail(selectedTaskId);
      } finally {
        if (!cancelled) timer = window.setTimeout(poll, 3000);
      }
    };
    timer = window.setTimeout(poll, 3000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [selectedTaskId, detail?.task?.status, refreshDetail]);

  if ((detailLoading && !detail) || !detail?.task) {
    return <div className="rsi-loading">{t('rsi.list.loading', { defaultValue: '加载中…' })}</div>;
  }

  const taskId = detail.task.task_id;
  const listItem = list.find((item) => item.task_id === selectedTaskId);
  const createdAt = listItem?.created_at ?? null;
  const tree = visibleRsiTree(detail.tree, detail.task.artifact_type);
  const isPresentation = detail.task.artifact_type === 'PRESENTATION';
  const hasPresentationScore =
    (liveProgress?.score ?? detail.task.progress?.score ?? detail.report?.best_score) != null;
  // Brief/大纲/内容阶段藏条；进入优化步骤或已有分数时展开。
  const showResultSummary = !isPresentation || pptOptimizeReady || hasPresentationScore;
  // 列表里的名称作兜底，避免详情接口偶发缺 name 时标题变成空白/两点。
  const headerTask =
    detail.task.name?.trim()
      ? detail.task
      : { ...detail.task, name: listItem?.name?.trim() || detail.task.task_id };

  return (
    <>
      <RsiDetailHeader
        task={headerTask}
        report={detail.report}
        tree={tree}
        createdAt={createdAt}
        onOpenAnalysis={() => setAnalysisTaskId(taskId)}
        onOpenConfig={() => setConfigOpen(true)}
        onOpenArtifact={(path, title) => {
          if (!selectedTaskId) return;
          setArtifactTitle(title);
          setArtifactSource({ taskId: selectedTaskId, path, initialFilePath: null });
        }}
      />
      <div className={'rsi-stage' + (isPresentation ? ' rsi-stage--presentation' : '')}>
        {showResultSummary ? (
          <RsiResultSummary
            task={detail.task}
            report={detail.report}
            usage={detail.usage}
            createdAt={createdAt}
            onOpenArtifact={(source, title) => {
              if (!selectedTaskId) return;
              setArtifactTitle(title);
              setArtifactSource(source);
            }}
          />
        ) : null}
        {isPresentation ? (
          <PresentationWorkbench
            task={detail.task}
            onArtifactReadyChange={handlePptArtifactReadyChange}
          />
        ) : (
          <RsiCanvasArea task={detail.task} tree={tree} />
        )}
      </div>
      {analysisTaskId === taskId && isPresentation && detail.task.status === 'COMPLETED' && (
        <PptAnalysisDialog taskId={analysisTaskId} onClose={() => setAnalysisTaskId(null)} />
      )}
      <ConfigInfoDialog open={configOpen} task={detail.task} onClose={() => setConfigOpen(false)} />
      {artifactSource && (
        <RsiArtifactDetailDialog
          source={artifactSource}
          title={artifactTitle}
          onClose={() => setArtifactSource(null)}
        />
      )}
    </>
  );
}
