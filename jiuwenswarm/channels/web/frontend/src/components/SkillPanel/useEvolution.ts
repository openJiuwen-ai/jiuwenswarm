/**
 * 技能经验（evolutions）页签 hook
 *
 * 从 index.tsx 抽取，逻辑保持不变。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { webRequest } from '../../services/webClient';
import { toast } from '../ui/Toast/toastStore';
import type { EvolutionEntry, EvolutionGetResponse, LoadState, SkillDetail } from './types';
import type { WithSessionFn } from './useHubMarketplace';

interface UseEvolutionParams {
  selectedSkill: SkillDetail | null;
  detailTab: 'content' | 'files' | 'experience' | 'members';
  withSession: WithSessionFn;
  fetchSkills: (refreshMarketplaces?: boolean) => Promise<void>;
}

export function useEvolution({ selectedSkill, detailTab, withSession, fetchSkills }: UseEvolutionParams) {
  const { t } = useTranslation();
  const [evolutionEntries, setEvolutionEntries] = useState<EvolutionEntry[]>([]);
  const [evolutionListState, setEvolutionListState] = useState<LoadState>('idle');
  const [evolutionMessage, setEvolutionMessage] = useState<string | null>(null);
  const [evolutionMessageType, setEvolutionMessageType] = useState<'success' | 'error' | null>(null);
  const [evolutionFormatError, setEvolutionFormatError] = useState<string | null>(null);
  const evolutionSaveTimerRef = useRef<number | null>(null);
  // Serialized saves: an in-flight save must finish before a follow-up save
  // (e.g. the immediate empty-list save after deleting the last entry) hits
  // the server, otherwise the order in which the two RPCs land is undefined.
  const saveQueueRef = useRef<Promise<void>>(Promise.resolve());
  const saveSeqRef = useRef(0);
  // Set while a delete is waiting for the entries effect: a delete that
  // empties the list must persist the empty list immediately (the debounced
  // saver skips empty lists), but only when the emptiness comes from a
  // delete, not from the initial load of an empty skill.
  const deletePendingRef = useRef(false);

  // ---- 技能经验（内联展示） ----
  const sortedEvolutionEntries = useMemo(
    () =>
      [...evolutionEntries].sort((a, b) => {
        const ta = a.timestamp || '';
        const tb = b.timestamp || '';
        return tb.localeCompare(ta);
      }),
    [evolutionEntries],
  );

  const fetchEvolutionEntries = useCallback(async () => {
    if (!selectedSkill) return;
    setEvolutionListState('loading');
    setEvolutionMessage(null);
    setEvolutionMessageType(null);
    setEvolutionFormatError(null);
    try {
      const data = await webRequest<EvolutionGetResponse>(
        'skills.evolution.get',
        withSession({ name: selectedSkill.name }),
      );
      if (!data.exists) {
        setEvolutionEntries([]);
        setEvolutionListState('success');
        return;
      }
      if (data.valid === false) {
        setEvolutionEntries([]);
        setEvolutionFormatError(data.detail || t('skills.evolution.errors.invalidFile'));
        setEvolutionListState('success');
        return;
      }
      setEvolutionEntries(data.entries || []);
      setEvolutionListState('success');
    } catch (error) {
      console.error(error);
      setEvolutionListState('error');
    }
  }, [selectedSkill, t, withSession]);

  useEffect(() => {
    if (detailTab === 'experience' && selectedSkill?.has_evolutions) {
      void fetchEvolutionEntries();
    }
  }, [detailTab, selectedSkill, fetchEvolutionEntries]);

  const handleEvolutionContentChange = useCallback((entryId: string, value: string) => {
    setEvolutionEntries((prev) =>
      prev.map((entry) => (entry.id === entryId ? { ...entry, change: { ...entry.change, content: value } } : entry)),
    );
  }, []);

  // 自动保存（带防抖）
  const saveEvolutionEntries = useCallback(
    async (entries: EvolutionEntry[]) => {
      if (!selectedSkill) return;
      const seq = ++saveSeqRef.current;
      const run = async () => {
        try {
          const data = await webRequest<{
            success: boolean;
            detail?: string;
            message?: string;
          }>('skills.evolution.save', withSession({ name: selectedSkill.name, entries }));
          if (!data.success) {
            throw new Error(data.detail || data.message || t('skills.evolution.errors.saveFailed'));
          }
          // Only the most recent save refreshes the catalog; saves that were
          // overtaken by a newer call skip the redundant refresh.
          if (seq === saveSeqRef.current) {
            await fetchSkills();
          }
        } catch (error) {
          console.error(error);
          setEvolutionMessage(null);
          setEvolutionMessageType(null);
          toast.open({
            id: 'skill-panel-action-error',
            content: t('skills.evolution.errors.saveFailed'),
            variant: 'error',
            duration: 8,
          });
        }
      };
      saveQueueRef.current = saveQueueRef.current.then(run);
      await saveQueueRef.current;
    },
    [selectedSkill, t, withSession, fetchSkills],
  );

  const handleEvolutionDeleteEntry = useCallback(
    (entryId: string) => {
      const confirmed = window.confirm(t('skills.evolution.deleteConfirm'));
      if (!confirmed) return;
      // Functional update: two rapid deletes must each build on the latest
      // list, otherwise the second delete (stale closure over
      // evolutionEntries) writes the first deleted entry back into state.
      deletePendingRef.current = true;
      setEvolutionEntries((prev) => prev.filter((entry) => entry.id !== entryId));
    },
    [t],
  );

  // 防抖保存：监听 evolutionEntries 变化
  useEffect(() => {
    if (detailTab !== 'experience' || !selectedSkill?.has_evolutions) {
      return;
    }
    if (evolutionEntries.length === 0) {
      // 防抖保存对空列表直接跳过，删掉最后一条时需要立即落库，
      // 否则重新进入详情页后已删条目会从服务端重新拉回。
      // deletePendingRef 保证只有删除导致的清空才立即保存，
      // 初始加载为空的技能不会误写服务端。
      if (deletePendingRef.current) {
        deletePendingRef.current = false;
        if (evolutionSaveTimerRef.current) {
          clearTimeout(evolutionSaveTimerRef.current);
          evolutionSaveTimerRef.current = null;
        }
        void saveEvolutionEntries([]);
      }
      return;
    }
    deletePendingRef.current = false;
    // 清除之前的计时器
    if (evolutionSaveTimerRef.current) {
      clearTimeout(evolutionSaveTimerRef.current);
    }
    // 设置新的防抖计时器
    evolutionSaveTimerRef.current = window.setTimeout(() => {
      evolutionSaveTimerRef.current = null;
      saveEvolutionEntries(evolutionEntries);
    }, 500);
    // 清理函数
    return () => {
      if (evolutionSaveTimerRef.current) {
        clearTimeout(evolutionSaveTimerRef.current);
      }
    };
  }, [evolutionEntries, detailTab, selectedSkill, saveEvolutionEntries]);

  return {
    sortedEvolutionEntries,
    evolutionListState,
    evolutionMessage,
    evolutionMessageType,
    evolutionFormatError,
    handleEvolutionContentChange,
    handleEvolutionDeleteEntry,
  };
}
