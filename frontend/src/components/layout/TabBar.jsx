import { useEffect, useRef, useState } from 'react';
import { MoreHorizontal, X } from 'lucide-react';
import { uiText as ui } from '../../i18n/uiText.js';
import { HOME_PATH } from '../../services/pageTabs.js';

/** The open pages as tabs under the header (services/pageTabs.js). Click shows a tab, × or a middle click closes it,
 *  ⋯ reloads the page on screen or closes the other / all tabs. 应用中心 stays. */
export default function TabBar({ tabs, activeKey, labelOf, onSelect, onClose, onRefresh, onCloseOthers, onCloseAll }) {
  const [menu, setMenu] = useState(false);
  const listRef = useRef(null);
  const menuRef = useRef(null);

  useEffect(() => {
    listRef.current?.querySelector('.ptab.on')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [activeKey, tabs.length]);
  useEffect(() => {
    if (!menu) return undefined;
    const away = e => { if (!menuRef.current?.contains(e.target)) setMenu(false); };
    document.addEventListener('mousedown', away);
    return () => document.removeEventListener('mousedown', away);
  }, [menu]);

  const pick = fn => () => { setMenu(false); fn(); };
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
      <div className="ptabs-more" ref={menuRef}>
        <button type="button" className="ptabs-btn" aria-label={ui('标签页操作')} title={ui('标签页操作')} aria-expanded={menu}
          onClick={() => setMenu(m => !m)}><MoreHorizontal size={16} strokeWidth={1.75} /></button>
        {menu && (
          <div className="ptabs-menu" role="menu">
            <button type="button" role="menuitem" onClick={pick(onRefresh)}>{ui('刷新当前页')}</button>
            <button type="button" role="menuitem" onClick={pick(onCloseOthers)}>{ui('关闭其他标签')}</button>
            <button type="button" role="menuitem" onClick={pick(onCloseAll)}>{ui('关闭全部标签')}</button>
          </div>
        )}
      </div>
    </div>
  );
}
