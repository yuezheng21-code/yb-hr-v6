import { currentLanguage } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
/**
 * Unified API client for YB-HR-V7 backend.
 * Uses Axios with the HttpOnly session cookie.
 */
import axios from 'axios';
import { queueOfflineRequest } from './offlineQueue.js';

// ── Axios instance ─────────────────────────────────────────────────
export const apiClient = axios.create({
  baseURL: '/',
  timeout: 30000,
  headers: { 'Content-Type': 'application/json' },
});

// Cookies authenticate ordinary requests; preserve an explicitly supplied bearer token.
apiClient.interceptors.request.use((config) => {
  config.headers['Accept-Language'] = currentLanguage();
  const token = typeof config.headers.Authorization === 'string'
    ? config.headers.Authorization.slice(7)
    : null;
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// Auth error response interceptor
apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401) {
      window.location.reload();
    }
    return Promise.reject(error);
  }
);

// ── Legacy fetch-based api() for backward compatibility ────────────
let _sessionExpired = false;

export async function api(path, { method = 'GET', body, token, idempotencyKey, queueOnNetworkError = false, username } = {}) {
  const headers = { 'Content-Type': 'application/json', 'Accept-Language': currentLanguage() };
  if (token) headers['Authorization'] = 'Bearer ' + token;
  if (idempotencyKey) headers['X-Idempotency-Key'] = idempotencyKey;

  const queue = async () => {
    await queueOfflineRequest({ path, body, idempotencyKey, username });
    return { queued: true, idempotencyKey };
  };
  if (queueOnNetworkError && idempotencyKey && typeof navigator !== 'undefined' && !navigator.onLine) return queue();

  let res;
  try {
    res = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
    });
  } catch (error) {
    if (queueOnNetworkError && idempotencyKey) return queue();
    throw error;
  }

  if (!res.ok) {
    if (queueOnNetworkError && idempotencyKey && [502, 503, 504].includes(res.status)) return queue();
    if (res.status === 401 && token && !_sessionExpired) {
      _sessionExpired = true;
      window.location.reload();
      return;
    }
    const payload = await res.json().catch(() => ({ detail: 'Network error' }));
    const detail = Array.isArray(payload.detail)
      ? payload.detail.map(d => [(d.loc || []).filter(x => x !== 'body').join('.'), d.msg].filter(Boolean).join(': ')).join('；')
      : (payload.detail && typeof payload.detail === 'object' ? payload.detail.message || JSON.stringify(payload.detail) : payload.detail);
    const error = new Error(uiText(detail || '请求失败，请稍后重试。'));
    error.sourceMessage = detail;
    error.status = res.status;
    try { window.__lastApiError = { path, method, status: res.status, detail: String(detail || res.statusText).slice(0, 300), at: new Date().toISOString() }; } catch { /* no window */ }
    if (payload.detail && typeof payload.detail === 'object' && !Array.isArray(payload.detail)) error.detail = payload.detail;
    throw error;
  }

  return res.json();
}

/** Reset session-expired guard */
export function resetSessionGuard() {
  _sessionExpired = false;
}

export async function downloadCsv(path, token, filename) {
  const headers = { 'Content-Type': 'application/json', 'Accept-Language': currentLanguage() };
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const res = await fetch(path, { method: 'GET', headers });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Download failed' }));
    throw new Error(uiText(typeof err.detail === 'string' ? err.detail : '请求失败，请稍后重试。'));
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'export.csv';
  a.click();
  URL.revokeObjectURL(url);
}

export async function downloadBlob(path, token, filename) {
  const headers = { 'Accept-Language': currentLanguage() };
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const res = await fetch(path, { method: 'GET', headers });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Download failed' }));
    throw new Error(uiText(typeof err.detail === 'string' ? err.detail : '请求失败，请稍后重试。'));
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'export';
  a.click();
  URL.revokeObjectURL(url);
}

export function pollHealth(onReady, onStatusUpdate) {
  let attempts = 0;
  const MAX = 120;
  const INTERVAL = 3000;
  let timer;

  const check = async () => {
    try {
      const res = await fetch('/health');
      const data = await res.json();
      if (data.db_ready === true) {
        onReady();
        return;
      }
      // Permanent failure — stop polling and let the user reach the login page.
      if (data.db_failed === true) {
        onStatusUpdate('error', data.db_status || '');
        onReady();
        return;
      }
      // Pass the raw db_status key; Login.jsx translates it via i18n.
      onStatusUpdate(data.db_status || 'starting');
    } catch {
      onStatusUpdate('connecting');
    }
    if (++attempts < MAX) {
      timer = setTimeout(check, INTERVAL);
    } else {
      onStatusUpdate('timeout');
      onReady(); // show login page anyway so users are not stuck forever
    }
  };

  timer = setTimeout(check, 500);
  return () => clearTimeout(timer);
}
