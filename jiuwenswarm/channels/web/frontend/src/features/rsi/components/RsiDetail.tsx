/**
 * RSI 右侧实验详情：Header（名称/Tag/操作按钮）+ 主展示框。
 * PRESENTATION 走 PresentationWorkbench；其余保持 ResultSummary + 过程树画布。
 * 详情数据来自 rsiStore，按 selectedTaskId 取。组件挂载时自动拉取详情。
 */
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useRsiStore } from '../rsiStore';
import { visibleRsiTree } from '../rsiPresentation';
import { RsiDetailHeader } from './RsiDetailHeader';
import { RsiResultSummary } from './RsiResultSummary';
import { RsiCanvasArea } from './RsiCanvasArea';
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

  const [configOpen, setConfigOpen] = useState(false);
  const [artifactSource, setArtifactSource] = useState<RsiArtifactSource | null>(null);
  const [artifactTitle, setArtifactTitle] = useState('RSI 产物');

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

  const createdAt = list.find((item) => item.task_id === selectedTaskId)?.created_at ?? null;
  const tree = visibleRsiTree(detail.tree, detail.task.artifact_type);
  const isPresentation = detail.task.artifact_type === 'PRESENTATION';

  return (
    <>
      <RsiDetailHeader
        task={detail.task}
        report={detail.report}
        tree={tree}
        createdAt={createdAt}
        onOpenConfig={() => setConfigOpen(true)}
        onOpenArtifact={(path, title) => {
          if (!selectedTaskId) return;
          setArtifactTitle(title);
          setArtifactSource({ taskId: selectedTaskId, path, initialFilePath: null });
        }}
      />
      {isPresentation ? (
        <PresentationWorkbench task={detail.task} />
      ) : (
        <div className="rsi-stage">
          <RsiResultSummary
            task={detail.task}
            report={detail.report}
            usage={detail.usage}
            onOpenArtifact={(source, title) => {
              if (!selectedTaskId) return;
              setArtifactTitle(title);
              setArtifactSource(source);
            }}
          />
          <RsiCanvasArea task={detail.task} tree={tree} />
        </div>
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
