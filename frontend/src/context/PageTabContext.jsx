import { createContext, useContext, useEffect, useRef } from 'react';

/** The tab a page is shown in (services/pageTabs.js). Outside a tab (phone, tests) a page is always the one on screen. */
export const PageTabContext = createContext({ active: true, setTitle: null });

/** App-wide tab controls for the header: close the tab on screen (a record's 返回 goes back to its list). */
export const PageTabsControl = createContext({ enabled: false, closeActive: null });

export const useTabActive = () => useContext(PageTabContext).active;

/** Name the tab of this page (a personnel record: the person's name). */
export function useTabTitle(title) {
  const { setTitle } = useContext(PageTabContext);
  useEffect(() => { if (setTitle && title) setTitle(title); }, [title, setTitle]);
}

/** load() now and every `ms` while the page's tab is on screen. A page left in a background tab does not poll; when its
 *  tab is shown again after more than `ms` it loads at once. A new load function (other filters) loads at once, as
 *  the plain interval effect it replaces did. */
export function usePolling(load, ms) {
  const active = useTabActive();
  const last = useRef({ at: 0, load: null });
  useEffect(() => {
    if (!active) return undefined;
    const run = () => { last.current = { at: Date.now(), load }; load(); };
    if (last.current.load !== load || Date.now() - last.current.at >= ms) run();
    const timer = setInterval(run, ms);
    return () => clearInterval(timer);
  }, [active, load, ms]);
}
