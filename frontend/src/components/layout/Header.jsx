import { useLang } from '../../context/LangContext.jsx';
import { NAV_ITEMS } from '../../router/index.jsx';
import { Menu } from 'lucide-react';

const ROLE_COLORS = { client:'#0ea5a4',admin:'#4f6ef7',hr:'#a78bfa',wh:'#f5a623',fin:'#2dd4a0',mgr:'#ff6b9d',sup:'#f0526c',worker:'#38bdf8' };

export default function Header({ user, currentPage, onMobileMenuOpen }) {
  const { t } = useLang();
  const roleColor = user ? (ROLE_COLORS[user.role] || '#6a7498') : '#6a7498';
  const navItem = NAV_ITEMS.find(n => n.key === currentPage);
  const pageLabel = navItem?.label || (navItem?.labelKey ? t(navItem.labelKey) : currentPage);

  return (
    <>
      <div className="mob-hdr">
        <button
          type="button" className="mob-menu-btn" aria-label="打开菜单"
          onClick={onMobileMenuOpen}
          // Respond to the touch directly and suppress the synthesized click, so the menu opens
          // even where tap→click conversion is unreliable, without firing twice.
          onTouchEnd={e => { e.preventDefault(); onMobileMenuOpen(); }}
        ><Menu size={20} strokeWidth={1.75} /></button>
        <h1 style={{ fontSize:14,fontWeight:600 }}>{pageLabel}</h1>
      </div>
      <div className="hdr">
        <h1>{pageLabel}</h1>
        <div className="hdr-r">
          <div className="uc">
            <div className="ua" style={{ background:roleColor }}>{user?.display_name?.[0]}</div>
            <div>
              <div className="un">{user?.display_name}</div>
              <div className="ur">{user?.role}</div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
