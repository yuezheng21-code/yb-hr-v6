import { useContext } from 'react';
import { roleLabel, uiText as ui } from '../../i18n/uiText.js';
import { PageTabsControl } from '../../context/PageTabContext.jsx';
import { useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeft, ChevronRight, LayoutGrid, Menu } from 'lucide-react';
import { useLang } from '../../context/LangContext.jsx';
import { useAuth } from '../../context/AuthContext.jsx';
import { NAV_ITEMS } from '../../router/index.jsx';
import { normalizeLayout, useNavLayout } from '../../services/navLayout.js';
import InstallApp from '../InstallApp.jsx';

const ROLE_COLORS = { client:'#0ea5a4',admin:'#4f6ef7',hr:'#a78bfa',wh:'#f5a623',fin:'#2dd4a0',mgr:'#ff6b9d',sup:'#f0526c',worker:'#38bdf8' };
const HOME = '/apps';
const atHomeOf = pathname => pathname === HOME;

/**
 * One navigation rule for every page:
 *   ← 返回  a detail page goes up to its list; otherwise one step back in this app, or to the app center
 *   应用中心 › 分组 › 页面 [› 详情]  every level is clickable; the group opens the app center at that group
 *   ▦ always back to the app center
 */
export function useBack() {
  const navigate = useNavigate();
  const location = useLocation();
  const parts = location.pathname.split('/').filter(Boolean);
  return () => {
    if (parts.length > 1) navigate('/' + parts[0]);
    else if ((window.history.state?.idx ?? 0) > 0) navigate(-1);
    else navigate(HOME);
  };
}

export default function Header({ user, currentPage, onMobileMenuOpen }) {
  const { t } = useLang();
  const { token } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const upOne = useBack();
  const tabs = useContext(PageTabsControl);
  // With tabs, 返回 on a record closes the record's tab and shows its list as it was left.
  const back = () => (tabs.enabled && location.pathname.split('/').filter(Boolean).length > 1 ? tabs.closeActive('/' + location.pathname.split('/')[1]) : upOne());
  // With tabs there is nothing to go back to on a page (the other pages stay open in their tabs): 返回 only on a record,
  // where it closes the record and shows its list.
  const showBack = !atHomeOf(location.pathname) && (!tabs.enabled || location.pathname.split('/').filter(Boolean).length > 1);
  const layout = useNavLayout(token);
  const roleColor = user ? (ROLE_COLORS[user.role] || '#6a7498') : '#6a7498';
  const navItem = NAV_ITEMS.find(n => n.key === currentPage);
  const pageLabel = (navItem?.label ? ui(navItem.label) : null) || (navItem?.labelKey ? t(navItem.labelKey) : currentPage);
  const group = normalizeLayout(layout).find(g => g.items.includes(currentPage))?.group;
  const depth = location.pathname.split('/').filter(Boolean).length;
  const atHome = location.pathname === HOME;
  const pagePath = '/' + (location.pathname.split('/')[1] || '');

  const crumbs = (
    <nav className="crumbs" aria-label={ui("位置")}>
      <button type="button" onClick={() => navigate(HOME)}>{ui("应用中心")}</button>
      {group && !atHome && <><ChevronRight size={12} /><button type="button" onClick={() => navigate(`${HOME}?g=${encodeURIComponent(group)}`)}>{ui(group)}</button></>}
      {!atHome && <><ChevronRight size={12} />{depth > 1 ? <button type="button" onClick={() => navigate(pagePath)}>{pageLabel}</button> : <b>{pageLabel}</b>}</>}
      {depth > 1 && <><ChevronRight size={12} /><b>{ui("详情")}</b></>}
    </nav>
  );

  return (
    <>
      <div className="mob-hdr" data-no-i18n>
        <button
          type="button" className="mob-menu-btn" aria-label={ui("打开菜单")}
          onClick={onMobileMenuOpen}
          // Respond to the touch directly and suppress the synthesized click, so the menu opens
          // even where tap→click conversion is unreliable, without firing twice.
          onTouchEnd={e => { e.preventDefault(); onMobileMenuOpen(); }}
        ><Menu size={20} strokeWidth={1.75} /></button>
        {showBack && <button type="button" className="nav-back" aria-label={ui("返回")} onClick={back}><ArrowLeft size={18} strokeWidth={1.75} /></button>}
        <h1 style={{ fontSize:14,fontWeight:600 }}>{depth > 1 ? `${pageLabel} · ${ui('详情')}` : pageLabel}</h1>
        <InstallApp compact />
        {!atHome && <button type="button" className="nav-home" aria-label={ui("应用中心")} onClick={() => navigate(HOME)}><LayoutGrid size={18} strokeWidth={1.6} /></button>}
      </div>
      <div className="hdr" data-no-i18n>
        <div className="hdr-l">
          {showBack && <button type="button" className="nav-back" onClick={back} title={ui("返回上一级")}><ArrowLeft size={16} strokeWidth={1.75} />{ui("返回")}</button>}
          <div>
            {crumbs}
            <h1>{depth > 1 ? `${pageLabel} · ${ui('详情')}` : pageLabel}</h1>
          </div>
        </div>
        <div className="hdr-r">
          <InstallApp />
          {!atHome && <button type="button" className="nav-home" onClick={() => navigate(HOME)} title={ui("应用中心")}><LayoutGrid size={16} strokeWidth={1.6} /></button>}
          <div className="uc">
            <div className="ua" style={{ background:roleColor }}>{user?.display_name?.[0]}</div>
            <div>
              <div className="un"><bdi data-no-i18n>{user?.display_name}</bdi></div>
              <div className="ur">{roleLabel(user?.role)}{user?.acting && <> · {ui('兼任')} · <bdi data-no-i18n>{user.acting.department}</bdi></>}</div>
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
