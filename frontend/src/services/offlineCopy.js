/**
 * The offline copy of API answers (service worker cache `api-cache-v1`, see vite.config.js) is kept by address only,
 * so it belongs to whoever was signed in when it was filled. A logout deletes it (services/auth.js). A session that
 * ends another way — it expired, the cookies were cleared, the tab was closed on a shared phone or the site tablet —
 * leaves it behind, and the next person who signs in and then loses the connection would be shown the previous
 * person's lists.
 *
 * So the copy carries its owner (the account id, nothing else), and it is dropped the moment a different account
 * signs in. Without storage to remember the owner it is dropped at every sign-in: the safe side.
 */
export const API_CACHE = 'api-cache-v1';
const OWNER_KEY = 'hr7_offline_owner';

export async function dropOfflineCopy(cacheStorage = globalThis.caches) {
  try { if (cacheStorage) await cacheStorage.delete(API_CACHE); } catch { /* no cache storage */ }
}

/** Called when an account's session starts or is restored. Resolves true when the copy was dropped. */
export function claimOfflineCopy(user, { storage = globalThis.localStorage, cacheStorage = globalThis.caches } = {}) {
  const owner = user && user.id != null ? String(user.id) : '';
  let previous = null;
  try { previous = storage.getItem(OWNER_KEY); } catch { /* no storage */ }
  if (owner && previous === owner) return Promise.resolve(false);
  try { storage.setItem(OWNER_KEY, owner); } catch { /* no storage */ }
  return dropOfflineCopy(cacheStorage).then(() => true);
}
