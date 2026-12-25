import type { CatalogItems } from './catalogCache';

export type CatalogSortField = 'update_time' | 'name' | 'hot_score' | 'install_count';

export interface CatalogListParams {
  filter?: string;
  source?: string | string[];
  category?: string;
  query?: string;
  installed?: boolean;
  page?: number;
  page_size?: number;
  sort_by?: CatalogSortField;
  order?: 'asc' | 'desc';
  refresh?: boolean;
  sourceId?: string;
}

export interface CatalogPageMeta {
  total: number;
  page: number;
  pageSize: number;
  hasMore: boolean;
  degraded: boolean;
  truncated: boolean;
  categories: Array<{ category: string; count: number }>;
}

export type PagedCatalogItems<T> = CatalogItems<T> & CatalogPageMeta;

interface PagePayload {
  total?: number;
  page?: number;
  page_size?: number;
  has_more?: boolean;
  degraded?: boolean;
  truncated?: boolean;
  categories?: Array<{ category?: string; count?: number }>;
}

export function attachCatalogPageMeta<T>(
  items: CatalogItems<T>,
  payload: PagePayload,
): PagedCatalogItems<T> {
  return Object.assign(items, {
    total: typeof payload.total === 'number' ? payload.total : items.length,
    page: typeof payload.page === 'number' ? payload.page : 1,
    pageSize: typeof payload.page_size === 'number' ? payload.page_size : items.length,
    hasMore: payload.has_more === true,
    degraded: payload.degraded === true,
    truncated: payload.truncated === true,
    categories: Array.isArray(payload.categories)
      ? payload.categories.map((entry) => ({
          category: String(entry?.category ?? ''),
          count: Number(entry?.count ?? 0),
        }))
      : [],
  });
}

/** Replace only the refreshed page so silent polling keeps earlier appended pages. */
export function replaceCatalogPage<T>(
  previous: T[],
  fresh: T[],
  page: number,
  pageSize: number,
): T[] {
  const start = (page - 1) * pageSize;
  if (page <= 1 || previous.length < start) return fresh;
  return previous.slice(0, start).concat(fresh);
}
