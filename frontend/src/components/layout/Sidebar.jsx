import { roleLabel, uiText as ui } from '../../i18n/uiText.js';
import { useState, useEffect } from 'react';
import { useLang, LangSwitcher } from '../../context/LangContext.jsx';
import { useAuth } from '../../context/AuthContext.jsx';
import { api } from '../../services/api.js';
import { GROUP_COLORS, buildMenu, useNavLayout } from '../../services/navLayout.js';
import { useTheme } from '../../context/ThemeContext.jsx';
import { ChevronDown, LogOut, Moon, Sun } from 'lucide-react';
import { brandMotto, brandCompanyName } from '../../brand.js';

const ROLE_COLORS = { client:'#0ea5a4',admin:'#4f6ef7',hr:'#a78bfa',wh:'#f5a623',fin:'#2dd4a0',mgr:'#ff6b9d',sup:'#f0526c',worker:'#38bdf8',chair:'#6d5ce8',ceo:'#7b61ff',operations_director:'#ef7b45',regional_manager:'#ef9a3d',warehouse_manager:'#dea336',team_leader:'#48a898',office_admin:'#8a7f5c' };

function useUnreadCount(token, enabled = true) {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!token || !enabled) return;
    const fetch_ = () => {
      api('/api/v1/messages/unread-count', { token })
        .then(d => setCount(d.unread || 0))
        .catch(() => {});
    };
    fetch_();
    const id = setInterval(fetch_, 30000);
    return () => clearInterval(id);
  }, [token, enabled]);
  return count;
}

// the 待办中心 total: the same badge as unread messages, refreshed every minute
function useInboxCount(token, enabled = true) {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!token || !enabled) return;
    const fetch_ = () => {
      api('/api/v1/inbox/count', { token })
        .then(d => setCount(d.total || 0))
        .catch(() => {});
    };
    fetch_();
    const id = setInterval(fetch_, 60000);
    return () => clearInterval(id);
  }, [token, enabled]);
  return count;
}

/** 身份切换 (services/acting.py): an account with a 兼任 appointment works in one identity at a time; switching reloads
 *  the app so every page asks again in the new identity. */
function ActingSwitch({ user, token }) {
  const [busy, setBusy] = useState(false);
  const options = user?.acting_options || [];
  if (!user || (!options.length && !user.acting)) return null;
  const switchTo = async value => {
    setBusy(true);
    try {
      await api('/api/v1/auth/acting', { method: 'POST', token, body: { assignment_id: value ? Number(value) : null } });
      window.location.assign('/');
    } catch (e) { setBusy(false); window.alert(e.message); }
  };
  return (
    <label className="sb-acting" title={ui('以哪个身份工作：切换后，系统完全按这个职能判断权限')}>
      <span>{ui('身份')}</span>
      <select value={user.acting?.id || ''} disabled={busy} onChange={e => switchTo(e.target.value)}>
        <option value="">{roleLabel(user.primary_role || user.role)} · {ui('主身份')}</option>
        {options.map(o => <option key={o.id} value={o.id}>{roleLabel(o.role)} · {ui('兼任')} · {o.department}</option>)}
      </select>
    </label>
  );
}

export default function Sidebar({ user, currentPage, onNavigate, onLogout }) {
  const { t, lang } = useLang();
  const motto = brandMotto(lang);
  const companyName = brandCompanyName(lang);
  const { token } = useAuth();
  const roleColor = user ? (ROLE_COLORS[user.role] || '#6a7498') : '#6a7498';
  const unreadCount = useUnreadCount(token, user?.role !== 'client');
  const inboxCount = useInboxCount(token, !!user && !['client', 'worker'].includes(user.role));
  const { theme, toggle } = useTheme();

  const layout = useNavLayout(token);
  const groups = user ? buildMenu(user, layout) : [];
  // Groups start closed so the pulled-out menu shows the group headers only (owner, 2026-11-16: 「拉出来太杂」); the
  // group holding the current page is always open, the ones opened by hand are remembered per browser, and a short
  // menu (a worker's few entries) stays fully open.
  const [opened, setOpened] = useState(() => {
    try { return JSON.parse(localStorage.getItem('nav_open') || '{}'); } catch { return {}; }
  });
  const toggleGroup = (name) => setOpened(prev => {
    const next = { ...prev, [name]: !prev[name] };
    try { localStorage.setItem('nav_open', JSON.stringify(next)); } catch { /* storage unavailable */ }
    return next;
  });
  const shortMenu = groups.reduce((n, g) => n + g.items.length, 0) <= 12;

  return (
    <>
      <div className="sb-hd">
        <div className="sb-logo" aria-hidden="true"><img src="/shenyi-mark.svg" alt="" /></div>
        <div><div className="sb-t" lang={lang}>{companyName}</div><div className="sb-s">{motto}</div></div>
      </div>
      <div className="nav" data-no-i18n>
        {groups.map((g, gi) => {
          const active = g.items.some(n => n.key === currentPage);
          const isOpen = active || shortMenu || !!opened[g.group];
          return (
            <div key={ui(g.group)} className={`ngrp-box${isOpen ? ' open' : ''}`} style={{ '--gc': GROUP_COLORS[gi % GROUP_COLORS.length] }}>
              <button className="ngrp" onClick={() => toggleGroup(g.group)} aria-expanded={isOpen}>
                <span className="ngrp-dot" />{ui(g.group)}<span className="ngrp-n">{g.items.length}</span>
                <ChevronDown size={14} className="ngrp-chev" />
              </button>
              {isOpen && g.items.map(n => {
                const Icon = n.icon;
                return (
                  <button key={n.key} className={`ni ${currentPage === n.key ? 'on' : ''}`} onClick={() => onNavigate(n.key)}>
                    <span className="ni-i">{Icon && <Icon size={16} strokeWidth={1.75} />}</span>
                    <span style={{ flex: 1 }}>{n.label ? ui(n.label) : t(n.labelKey)}</span>
                    {n.key === 'messages' && unreadCount > 0 && (
                      <span className="ni-badge">{unreadCount > 99 ? '99+' : unreadCount}</span>
                    )}
                    {n.key === 'inbox' && inboxCount > 0 && (
                      <span className="ni-badge">{inboxCount > 99 ? '99+' : inboxCount}</span>
                    )}
                  </button>
                );
              })}
            </div>
          );
        })}
      </div>
      <div className="sb-ft" data-no-i18n>
        <div className="sb-user">
          <div className="ua" style={{ background: roleColor }}>{user?.display_name?.[0] || '?'}</div>
          <div style={{ minWidth: 0 }}>
            <div className="un" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}><bdi data-no-i18n>{user?.display_name}</bdi></div>
            <div className="ur">{roleLabel(user?.role)}{user?.acting && <> · {ui('兼任')} · <bdi>{user.acting.department}</bdi></>}</div>
          </div>
        </div>
        <ActingSwitch user={user} token={token} />
        <div className="sb-tools">
          <LangSwitcher />
          <button className="icon-btn" onClick={toggle} title={ui(theme === 'light' ? '深色模式' : '浅色模式')}>
            {theme === 'light' ? <Moon size={15} strokeWidth={1.75} /> : <Sun size={15} strokeWidth={1.75} />}
          </button>
        </div>
        <button className="sb-btn dg" onClick={onLogout}><LogOut size={15} strokeWidth={1.75} />{t('c.logout')}</button>
      </div>
    </>
  );
}
