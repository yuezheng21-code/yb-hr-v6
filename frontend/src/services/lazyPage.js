// Pages are fetched when they are first opened (App.jsx). Two things follow from that:
//
// 1. A page can fail to load: after a release the file names of the version a browser is still running are gone from
//    the server, and without a connection nothing can be fetched. React keeps such a failure, so "try again" cannot
//    work: only reloading the app helps. PageLoadError lets the error box say exactly that
//    (components/ErrorBoundary.jsx).
// 2. Office users keep the app open all day and across releases. For them the remaining pages are fetched in the
//    background once the app is idle (preloadPages), so a page opened hours later is already in the browser.
import { lazy } from 'react';

export class PageLoadError extends Error {
  constructor(cause) {
    super(cause?.message || 'The page could not be loaded');
    this.name = 'PageLoadError';
    this.cause = cause;
  }
}

export const isPageLoadError = error => error?.name === 'PageLoadError';

export const pageLoader = importer => () => importer().catch(error => { throw new PageLoadError(error); });

const loaders = [];

export function lazyPage(importer) {
  const load = pageLoader(importer);
  loaders.push(load);
  return lazy(load);
}

const isOnline = () => typeof navigator === 'undefined' || navigator.onLine !== false;
const savesData = () => typeof navigator !== 'undefined' && navigator.connection?.saveData === true;
const idle = () => new Promise(resolve => {
  if (typeof requestIdleCallback === 'function') requestIdleCallback(() => resolve(), { timeout: 1500 });
  else setTimeout(resolve, 80);
});

let started = false;

// One page at a time, each when the browser has nothing else to do. Stops at the first failure (connection lost, or a
// release in between): what was fetched until then stays usable. Returns how many pages are loaded.
export async function preloadPages({ pages = loaders, pause = idle, online = isOnline, saveData = savesData, once = true } = {}) {
  if (once) {
    if (started) return 0;
    started = true;
  }
  if (saveData()) return 0;
  let done = 0;
  for (const load of pages) {
    if (!online()) break;
    try { await load(); } catch { break; }
    done += 1;
    await pause();
  }
  return done;
}
