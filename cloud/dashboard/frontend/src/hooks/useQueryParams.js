import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';

const VALID_PAGE_SIZES = [10, 25, 50, 100];

/**
 * Shared URL query-param pagination and debounced search hook for dashboard list pages.
 */
export function usePaginatedQueryParams(defaultPageSize = 25, debounceMs = 250) {
  const [searchParams, setSearchParams] = useSearchParams();
  const page = Math.max(1, parseInt(searchParams.get('page') || '1', 10));
  const rawSize = parseInt(searchParams.get('page_size') || String(defaultPageSize), 10);
  const pageSize = VALID_PAGE_SIZES.includes(rawSize) ? rawSize : defaultPageSize;
  const qParam = searchParams.get('q') || '';
  const [searchInput, setSearchInput] = useState(qParam);

  const updateParams = useCallback(
    (patch, resetPage = true) => {
      const next = new URLSearchParams(searchParams);
      Object.entries(patch).forEach(([k, v]) => {
        if (!v || v === 'ALL') next.delete(k);
        else next.set(k, String(v));
      });
      if (resetPage) next.set('page', '1');
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams]
  );

  useEffect(() => {
    const t = setTimeout(() => {
      if (searchInput.trim() !== qParam) updateParams({ q: searchInput.trim() });
    }, debounceMs);
    return () => clearTimeout(t);
  }, [searchInput, qParam, debounceMs, updateParams]);

  return {
    searchParams,
    page,
    pageSize,
    qParam,
    searchInput,
    setSearchInput,
    updateParams,
  };
}
