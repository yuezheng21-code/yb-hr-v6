import { formatCount } from '../i18n/counts.js';
import { uiText as ui } from '../i18n/uiText.js';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../services/api.js';
import { useLocation, useNavigate } from 'react-router-dom';
import { MindMap } from '../components/viz/index.jsx';
import { brandShortName } from '../brand.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { GROUP_COLORS, buildMenu, normalizeLayout, saveNavLayout, useNavLayout } from '../services/navLayout.js';
import { NAV_ITEMS } from '../router/index.jsx';

const ITEM_BY_KEY = Object.fromEntries(NAV_ITEMS.filter(n => n.key).map(n => [n.key, n]));

/** One tile per module, grouped by department; admin can drag tiles between groups for everyone. */
export default function AppCenter({ token, user, keyToPath }) {
  const { t, lang } = useLang();
  const toast = useToast();
  const navigate = useNavigate();
  const location = useLocation();
  const focusGroup = new URLSearchParams(location.search).get('g');
  const [view, setView] = useState(() => { try { return localStorage.getItem('ac_view') || 'tiles'; } catch { return 'tiles'; } });
  const pickView = v => { setView(v); try { localStorage.setItem('ac_view', v); } catch { /* storage unavailable */ } };
  const saved = useNavLayout(token);
  const [draft, setDraft] = useState(null);
  const [drag, setDrag] = useState(null);
  const [busy, setBusy] = useState(false);
  const [counts, setCounts] = useState({});
  const isAdmin = user?.role === 'admin';
  const editing = draft !== null;

  // Live numbers on tiles: what is waiting where (admin overview).
  useEffect(() => {
    if (!isAdmin) return;
    api('/api/v1/admin/overview', { token }).then(o => {
      const d = o.data || {};
      setCounts({ timesheets: d.timesheets_pending, operations: (d.ops_pending || 0) + (d.ops_unmatched || 0), employees: d.employees });
    }).catch(() => {});
  }, [token, isAdmin]);

  useEffect(() => {
    if (!focusGroup) return;
    const el = document.getElementById(`ac-g-${focusGroup}`);
    el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [focusGroup, saved]);

  const groups = useMemo(() => editing
    ? draft.map(g => ({ group: g.group, items: g.items.map(k => ITEM_BY_KEY[k]).filter(Boolean) }))
    : buildMenu(user, saved), [editing, draft, user, saved]);
  const label = item => (item.label ? ui(item.label) : t(item.labelKey));

  const moveItem = (key, toGroup, beforeKey) => setDraft(prev => {
    const next = prev.map(g => ({ ...g, items: g.items.filter(k => k !== key) }));
    const target = next[toGroup].items;
    const at = beforeKey ? target.indexOf(beforeKey) : -1;
    target.splice(at < 0 ? target.length : at, 0, key);
    return next;
  });
  const updateGroup = (index, patch) => setDraft(prev => prev.map((g, i) => i === index ? { ...g, ...patch } : g));
  const moveGroup = (index, step) => setDraft(prev => {
    const next = [...prev];
    const to = index + step;
    if (to < 0 || to >= next.length) return prev;
    [next[index], next[to]] = [next[to], next[index]];
    return next;
  });
  const save = async (layout) => {
    if (layout && layout.some(g => !g.group.trim())) { toast('分组名称不能为空', 'err'); return; }
    setBusy(true);
    try {
      await saveNavLayout(token, layout && layout.map(g => ({ group: g.group.trim(), items: g.items })));
      setDraft(null);
      toast(layout ? '布局已保存，所有人的菜单同步更新' : '已恢复默认布局', 'ok');
    } catch (e) { toast(e.message, 'err'); }
    finally { setBusy(false); }
  };
  const onDrop = (groupIndex, beforeKey) => (e) => {
    e.preventDefault();
    e.stopPropagation();
    if (drag && drag !== beforeKey) moveItem(drag, groupIndex, beforeKey);
    setDrag(null);
  };

  return (
    <div className="mz app-center" data-no-i18n>
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <h2 style={{ margin: 0 }}>{ui("应用中心")}</h2>
          <div className="tm" style={{ marginTop: 6 }}>
            {ui(editing ? '拖动图标到其他分组或位置；保存后左侧菜单和所有人的应用中心同步更新（各角色仍只看到自己有权限的功能）。'
              : isAdmin ? '管理员可见全部功能。点「编辑布局」可拖拽调整分类和顺序。' : '点击图标进入对应功能。')}
          </div>
        </div>
        {!editing && <div className="vz-switch" role="tablist" aria-label={ui("视图")}>
          <button className={view === 'tiles' ? 'on' : ''} onClick={() => pickView('tiles')}>{ui("磁贴")}</button>
          <button className={view === 'mind' ? 'on' : ''} onClick={() => pickView('mind')}>{ui("脑图")}</button>
        </div>}
        {isAdmin && <div className="ab" style={{ gap: 8 }}>
          {!editing && <button className="mz-btn mz-btn-primary" onClick={() => { pickView('tiles'); setDraft(normalizeLayout(saved)); }}>{ui("编辑布局")}</button>}
          {editing && <>
            <button className="mz-btn" disabled={busy} onClick={() => setDraft(prev => [...prev, { group: '新分组', items: [] }])}>{ui("+ 新分组")}</button>
            <button className="mz-btn" disabled={busy} onClick={() => window.confirm(ui('恢复系统默认的分组和顺序？')) && save(null)}>{ui("恢复默认")}</button>
            <button className="mz-btn" disabled={busy} onClick={() => setDraft(null)}>{ui("取消")}</button>
            <button className="mz-btn mz-btn-primary" disabled={busy} onClick={() => save(draft)}>{ui("保存布局")}</button>
          </>}
        </div>}
      </div>

      {!editing && view === 'mind' && <div className="vz-card"><MindMap center={brandShortName(lang)}
        branches={groups.map(g => ({ label: ui(g.group), children: g.items.map(item => ({ key: item.key, label: label(item), icon: item.icon, n: counts[item.key], onClick: () => navigate(keyToPath[item.key] || '/') })) }))} /></div>}

      {(editing || view === 'tiles') && groups.map((g, gi) => {
        const color = GROUP_COLORS[gi % GROUP_COLORS.length];
        return (
          <section key={gi} id={`ac-g-${g.group}`} className={`ac-group${focusGroup === g.group ? ' ac-focus' : ''}${editing ? ' ac-editing' : ''}`} style={{ '--ac': color }}
                   onDragOver={e => editing && e.preventDefault()} onDrop={editing ? onDrop(gi, null) : undefined}>
            <div className="ac-head">
              {editing
                ? <>
                    <input className="ac-name" value={draft[gi].group} maxLength={20} onChange={e => updateGroup(gi, { group: e.target.value })} />
                    <button className="mz-btn mz-btn-s" onClick={() => moveGroup(gi, -1)} disabled={gi === 0} title={ui("上移分组")}>↑</button>
                    <button className="mz-btn mz-btn-s" onClick={() => moveGroup(gi, 1)} disabled={gi === groups.length - 1} title={ui("下移分组")}>↓</button>
                    {!g.items.length && <button className="mz-btn mz-btn-s" onClick={() => setDraft(prev => prev.filter((_, i) => i !== gi))}>{ui("删除空分组")}</button>}
                  </>
                : <h3>{ui(g.group)}</h3>}
              <span className="tm">{formatCount(g.items.length, 'apps', lang)}</span>
            </div>
            <div className="ac-grid">
              {g.items.map(item => {
                const Icon = item.icon;
                return (
                  <button key={item.key} className={`ac-tile${drag === item.key ? ' ac-drag' : ''}`}
                          data-nav={item.key} data-path={keyToPath[item.key] || '/'}   /* read by the patrol's page sweep: the menu as this account really has it */
                          draggable={editing}
                          onDragStart={() => setDrag(item.key)} onDragEnd={() => setDrag(null)}
                          onDragOver={e => editing && e.preventDefault()} onDrop={editing ? onDrop(gi, item.key) : undefined}
                          onClick={() => !editing && navigate(keyToPath[item.key] || '/')}>
                    <span className="ac-icon">{Icon && <Icon size={26} strokeWidth={1.8} />}
                      {counts[item.key] > 0 && <span className={`ac-badge${item.key === 'employees' ? ' info' : ''}`}>{counts[item.key]}</span>}</span>
                    <span className="ac-label">{label(item)}</span>
                  </button>
                );
              })}
              {editing && !g.items.length && <div className="ac-empty">{ui("把图标拖到这里")}</div>}
            </div>
          </section>
        );
      })}
    </div>
  );
}
