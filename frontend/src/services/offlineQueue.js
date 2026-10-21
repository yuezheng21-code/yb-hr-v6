const DB_NAME = 'yb-hr-offline-outbox-v1';
const STORE_NAME = 'outbox';
const CHANGE_EVENT = 'yb-offline-queue-change';

function notifyChange() {
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(CHANGE_EVENT));
}

function openQueueDb() {
  return new Promise((resolve, reject) => {
    if (!('indexedDB' in window)) return reject(new Error('此浏览器不支持本地暂存'));
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        const store = db.createObjectStore(STORE_NAME, { keyPath: 'id' });
        store.createIndex('username', 'username', { unique: false });
        store.createIndex('queuedAt', 'queuedAt', { unique: false });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error('无法打开本地暂存'));
  });
}

function txRequest(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error('本地暂存读写失败'));
  });
}

async function withStore(mode, callback) {
  const db = await openQueueDb();
  try {
    const tx = db.transaction(STORE_NAME, mode);
    const result = await callback(tx.objectStore(STORE_NAME));
    await new Promise((resolve, reject) => {
      tx.oncomplete = resolve;
      tx.onerror = () => reject(tx.error || new Error('本地暂存事务失败'));
      tx.onabort = () => reject(tx.error || new Error('本地暂存事务已取消'));
    });
    return result;
  } finally { db.close(); }
}

export async function queueOfflineRequest({ path, body, idempotencyKey, username }) {
  if (!username || !idempotencyKey || !path?.startsWith('/api/')) {
    throw new Error('本地暂存信息不完整');
  }
  const payload = JSON.stringify(body ?? {});
  if (payload.length > 64_000) throw new Error('本地暂存内容过大');
  const entry = {
    id: `${username}:${idempotencyKey}`, username, path, method: 'POST',
    body: JSON.parse(payload), idempotencyKey, queuedAt: new Date().toISOString(),
    attempts: 0, lastError: null,
  };
  await withStore('readwrite', store => txRequest(store.put(entry)));
  notifyChange();
  return entry;
}

export async function listOfflineRequests(username) {
  if (!username) return [];
  return withStore('readonly', store => txRequest(store.index('username').getAll(username)));
}

export async function offlineRequestCount(username) {
  return (await listOfflineRequests(username)).length;
}

export async function flushOfflineQueue({ token, username }) {
  if (!username || !navigator.onLine) return { sent: 0, remaining: await offlineRequestCount(username) };
  const pending = (await listOfflineRequests(username)).sort((a, b) => a.queuedAt.localeCompare(b.queuedAt));
  let sent = 0;
  for (const entry of pending) {
    const headers = { 'Content-Type': 'application/json', 'X-Idempotency-Key': entry.idempotencyKey };
    if (token) headers.Authorization = `Bearer ${token}`;
    try {
      const response = await fetch(entry.path, {
        method: entry.method, headers, credentials: 'same-origin', body: JSON.stringify(entry.body),
      });
      if (response.ok) {
        await withStore('readwrite', store => txRequest(store.delete(entry.id)));
        sent += 1;
        continue;
      }
      if (response.status >= 400 && response.status < 500 && response.status !== 429) {
        entry.attempts += 1;
        entry.lastError = `提交未通过校验或权限检查 (${response.status})`;
        await withStore('readwrite', store => txRequest(store.put(entry)));
        break;
      }
      if (response.status === 429 || response.status >= 500) {
        entry.attempts += 1;
        entry.lastError = `服务器暂不可用 (${response.status})`;
        await withStore('readwrite', store => txRequest(store.put(entry)));
      }
      break;
    } catch { break; }
  }
  notifyChange();
  return { sent, remaining: await offlineRequestCount(username) };
}

export function offlineQueueChangeEvent() { return CHANGE_EVENT; }

