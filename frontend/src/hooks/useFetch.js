import { useState, useEffect, useCallback } from 'react';
import { api } from '../services/api.js';

/**
 * Data-fetching hook backed by the unified fetch api() client.
 * Authentication is handled automatically by the HttpOnly session cookie, so no
 * token needs to be passed here.
 * @param {string} url  - API path to GET
 * @param {object} options - Optional api() options
 */
export function useFetch(url, options = {}) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const fetchData = useCallback(async () => {
    if (!url) return;
    setLoading(true);
    setError(null);
    try {
      const response = await api(url, options);
      setData(response);
    } catch (err) {
      setError(err.message || 'Fetch failed');
    } finally {
      setLoading(false);
    }
  }, [url]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  return { data, loading, error, refetch: fetchData };
}
