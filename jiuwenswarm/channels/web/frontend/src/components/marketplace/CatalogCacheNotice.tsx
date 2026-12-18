import { useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
// 直接从 Toast 模块深引入(不走 ../ui barrel):本组件被 market-visual-contract 测试以 esbuild 独立打包,
// barrel 会连带拉入 ?react 等 Vite 专属导入。
import { toast } from '../ui/Toast/toastStore';
import {
  catalogCacheNotice,
  catalogCacheTimestamp,
  formatCatalogCacheUpdatedAt,
  type CatalogCacheMetadata,
} from '../../features/catalogCache';

/** 常驻缓存提示 toast 的 testId(DOM 契约,保持稳定);业务去重 id 按实例派生,多实例互不干扰。 */
const CACHE_NOTICE_TOAST_ID = 'marketplace-cache-notice';
let cacheNoticeToastSeq = 0;

/** Keep stale data visible without a toast unless the catalog refresh fails. */
export function CatalogCacheNotice({ cache }: { cache?: CatalogCacheMetadata }) {
  const { t, i18n } = useTranslation();
  const notice = catalogCacheNotice(cache);
  const kind = notice?.kind;
  const updatedAt = notice?.updatedAt;
  const language = i18n.language;
  const toastKeyRef = useRef<number | null>(null);
  // 业务 id 按实例派生:同实例的原地更新共用一条;两个实例同时挂载时各持有一条,卸载互不影响
  const toastIdRef = useRef(`${CACHE_NOTICE_TOAST_ID}:${++cacheNoticeToastSeq}`);

  useEffect(() => {
    if (kind !== 'error') {
      if (toastKeyRef.current !== null) {
        toast.close(toastKeyRef.current);
        toastKeyRef.current = null;
      }
      return;
    }
    const updatedText = formatCatalogCacheUpdatedAt(updatedAt, language);
    const updatedTimestamp = catalogCacheTimestamp(updatedAt);
    toastKeyRef.current = toast.open({
      id: toastIdRef.current,
      content: (
        <>
          {t('marketplace.cache.refreshFailed')}
          {updatedText && updatedTimestamp !== null && (
            <time data-testid="marketplace-cache-updated" dateTime={new Date(updatedTimestamp).toISOString()}>
              {' '}
              {t('marketplace.cache.updatedAt', { time: updatedText })}
            </time>
          )}
        </>
      ),
      variant: 'info',
      position: 'right',
      duration: 0,
      testId: CACHE_NOTICE_TOAST_ID,
      dataVariant: kind,
    });
  }, [kind, updatedAt, language]);

  // 组件卸载(所在面板关闭/切页)时收起提示,不留孤儿 toast。
  useEffect(() => {
    return () => {
      if (toastKeyRef.current !== null) {
        toast.close(toastKeyRef.current);
        toastKeyRef.current = null;
      }
    };
  }, []);

  return null;
}
