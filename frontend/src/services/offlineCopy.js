/**
 * The offline copy of API answers (service worker cache `api-cache-v1`, see vite.config.js) is kept by address only,
 * so it belongs to whoever was signed in when it was filled. A logout deletes it (services/auth.js). A session that ends
 * another way — it expired, the cookies were cleared, the tab was closed on a shared phone or the site tablet —
 * leaves it behind, and the next person who signs in and then loses the connection would be shown the previous
 * person's lists.
 *
 * So the copy carries its owner (the account id, nothing else), and it is dropped the moment a different account
 * signs in. Without storage to remember the owner it is dropped at every sign-in: the safe side. The owner is cleared
 * before the delete and written only once the copy is really gone, so after a failed delete nobody owns it and the next
 * sign-in of anyone — the same account or another — tries again.
 *
 * Not covered (as before): answers a second open tab of the previous account writes after the new account has signed
 * in — the cache keeps them for at most 5 minutes (expiration in vite.config.js).
 */
export const API_CACHE = 'api-cache-v1';
const OWNER_KEY = 'hr7_offline_owner';

// Reading globalThis.localStorage / globalThis.caches can itself throw (site data blocked, sandboxed frame): sign-in and
// logout must work all the same.
const safe = read => { try { return read(); } catch { return undefined; } };

/** Delete the copy. Resolves true when it is gone or there is none (no cache storage), false when it could not be removed.
 *  cacheStorage: omit for the browser's, null for "there is none". */
export async function dropOfflineCopy(cacheStorage) {
  const storage = cacheStorage === undefined ? safe(() => globalThis.caches) : cacheStorage;
  try { if (storage) await storage.delete(API_CACHE); return true; } catch { return false; }
}

/** Called when an account's session starts or is restored. Resolves true when the copy was dropped (or there was none to
 *  drop and the owner changed), false when it stays (same owner) or could not be removed. */
export function claimOfflineCopy(user, options = {}) {
  const storage = 'storage' in options ? options.storage : safe(() => globalThis.localStorage);
  // the account and the 兼任 identity it works in (身份切换): answers cached in one function never show in another
  const owner = user && user.id != null ? String(user.id) + (user.acting?.id ? `@${user.acting.id}` : '') : '';
  let previous = null;
  try { previous = storage.getItem(OWNER_KEY); } catch { /* no storage */ }
  if (owner && previous === owner) return Promise.resolve(false);
  // The copy no longer belongs to the previous owner, and does not yet to this one: until the delete has gone through, the
  // owner is unknown. (Leaving the old owner would let the cache fill with this account's answers under the old name, and
  // the old account's next sign-in would find them its own.)
  try { storage.removeItem(OWNER_KEY); } catch { /* no storage */ }
  return dropOfflineCopy('cacheStorage' in options ? options.cacheStorage : undefined).then(dropped => {
    if (dropped) { try { storage.setItem(OWNER_KEY, owner); } catch { /* no storage */ } }
    return dropped;
  });
}
