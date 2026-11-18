import { useEffect, useRef, useState } from 'react';
import { MoreHorizontal, X } from 'lucide-react';
import { uiText as ui } from '../../i18n/uiText.js';
import { HOME_PATH } from '../../services/pageTabs.js';

/** The open pages as tabs under the header (services/pageTabs.js). Click shows a tab, × or a middle click closes it;
 *  right click (or ⋯ for the tab on screen): reload, open the page once more, close, close the others / those to the
 *  right / all. 应用中心 stays. */
export default function TabBar({ tabs, activeKey, labelOf, onSelect, onClose, onRefresh, onDuplicate, onCloseOthers, onCloseRight, onCloseAll }) {
  const [menu, setMenu] = useState(null);          // { key, x, y } (right click) or { key, more: true } (⋯)
  const listRef = useRef(null);
  const menuRef = useRef(null);

  useEffect(() => {
    listRef.current?.querySelector('.ptab.on')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [activeKey, tabs.length]);
  useEffect(() => {
    if (!menu) return undefined;
    const away = e => { if (!menuRef.current?.contains(e.target)) setMenu(null); };
    const esc = e => { if (e.key === 'Escape') setMenu(null); };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('mousedown', away); document.removeEventListener('keydown', esc); };
  }, [menu]);

  const target = menu && tabs.find(t => t.key === menu.key);
  const pick = fn => () => { const tab = target; setMenu(null); if (tab) fn(tab); };
  const last = tabs.length && tabs[tabs.length - 1].key === target?.key;
  const items = target && (
    <div className="ptabs-menu" role="menu" ref={menuRef}
      style={menu.more ? undefined : { position: 'fixed', top: menu.y, left: menu.x, right: 'auto' }}>
      <div className="ptabs-menu-t"><bdi>{labelOf(target)}</bdi></div>
      <button type="button" role="menuitem" onClick={pick(onRefresh)}>{ui('刷新当前页')}</button>
      <button type="button" role="menuitem" onClick={pick(onDuplicate)}>{ui('在新标签页再开一个')}</button>
      {target.key !== HOME_PATH && <button type="button" role="menuitem" onClick={pick(onClose)}>{ui('关闭')}</button>}
      <button type="button" role="menuitem" onClick={pick(onCloseOthers)}>{ui('关闭其他标签')}</button>
      {!last && <button type="button" role="menuitem" onClick={pick(onCloseRight)}>{ui('关闭右侧标签')}</button>}
      <button type="button" role="menuitem" onClick={() => { setMenu(null); onCloseAll(); }}>{ui('关闭全部标签')}</button>
    </div>
  );

  return (
    <div className="ptabs" data-no-i18n>
      <div className="ptabs-list" role="tablist" aria-label={ui('已打开的页面')} ref={listRef}>
        {tabs.map(tab => {
          const on = tab.key === activeKey;
          const label = labelOf(tab);
          return (
            <div
              key={tab.key} role="tab" tabIndex={on ? 0 : -1} aria-selected={on} title={label}
              className={`ptab${on ? ' on' : ''}`}
              onClick={() => onSelect(tab)}
              onMouseDown={e => { if (e.button === 1) e.preventDefault(); }}
              onAuxClick={e => { if (e.button === 1 && tab.key !== HOME_PATH) { e.preventDefault(); onClose(tab); } }}
              onContextMenu={e => {
                e.preventDefault();
                setMenu({ key: tab.key, x: Math.min(e.clientX, window.innerWidth - 200), y: Math.min(e.clientY, window.innerHeight - 260) });
              }}
              onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(tab); }
                else if (e.key === 'Delete' && tab.key !== HOME_PATH) onClose(tab);
              }}
            >
              <span className="ptab-l"><bdi>{label}</bdi></span>
              {tab.key !== HOME_PATH && (
                <button type="button" className="ptab-x" aria-label={`${ui('关闭')} ${label}`} tabIndex={-1}
                  onClick={e => { e.stopPropagation(); onClose(tab); }}><X size={12} strokeWidth={2} /></button>
              )}
            </div>
          );
        })}
      </div>
      <div className="ptabs-more">
        <button type="button" className="ptabs-btn" aria-label={ui('标签页操作')} title={ui('标签页操作')} aria-expanded={!!menu?.more}
          onMouseDown={e => { if (menu?.more) e.stopPropagation(); }}
          onClick={() => setMenu(m => (m?.more ? null : activeKey ? { key: activeKey, more: true } : null))}><MoreHorizontal size={16} strokeWidth={1.75} /></button>
        {menu?.more && items}
      </div>
      {menu && !menu.more && items}
    </div>
  );
}
