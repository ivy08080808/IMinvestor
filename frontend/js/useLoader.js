// Small composable: run an async API call, expose data / error / loading.
import { ref } from './vue.js';

export const PAGE_SIZE = 10;

export function useLoader(fn, { immediate = true } = {}) {
  const data = ref(null);
  const error = ref(null);
  const loading = ref(false);
  let request = 0;
  async function reload(...args) {
    const current = ++request;
    loading.value = true;
    error.value = null;
    try {
      const result = await fn(...args);
      if (current === request) data.value = result;
    } catch (e) {
      if (current === request) error.value = e;
    } finally {
      if (current === request) loading.value = false;
    }
    return data.value;
  }
  if (immediate) reload();
  return { data, error, loading, reload };
}

export function usePagedLoader(fetchRows, initialFilter) {
  const list = useLoader(async (page = 1, filter = initialFilter) => {
    const limit = PAGE_SIZE + 1;
    let rows = await fetchRows(limit, (page - 1) * PAGE_SIZE, filter);
    if (page > 1 && !rows.length) {
      page = 1;
      rows = await fetchRows(limit, 0, filter);
    }
    return { page, filter, rows: rows.slice(0, PAGE_SIZE), hasNext: rows.length > PAGE_SIZE };
  });

  function goTo(page) {
    if (page > 0 && !list.loading.value) return list.reload(page, list.data.value?.filter ?? initialFilter);
  }

  return {
    data: list.data,
    error: list.error,
    loading: list.loading,
    goTo,
    search: filter => list.reload(1, filter),
    refresh: () => goTo(list.data.value?.page ?? 1),
  };
}
