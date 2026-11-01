import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../services/api.js';

/**
 * 选人：pick colleagues from the directory instead of typing a name.
 *   token      – bearer token (cookie sessions work without it)
 *   value      – string[] of usernames chosen
 *   onChange   – (usernames: string[]) => void
 *   roles      – string[] | undefined: only these roles are offered (undefined = everyone except workers / clients)
 *   max        – how many may be picked (default 10); single=true means exactly one
 *   placeholder, disabled
 * The list is loaded once per roles set and shared by every picker on the page.
 */
const cache = new Map();
function loadUsers(token, roles) {
  const key = (roles || []).slice().sort().join(',');
  if (!cache.has(key)) {
    const p = api(`/api/v1/directory/users${key ? `?roles=${encodeURIComponent(key)}` : ''}`, { token })
      .catch(err => { cache.delete(key); throw err; });
    cache.set(key, p);
  }
  return cache.get(key);
}
export function clearUserPickerCache() { cache.clear(); }

export default function UserPicker({ token, value, onChange, roles, max = 10, placeholder, single = false, disabled = false }) {
  const [people, setPeople] = useState(null);
  const [error, setError] = useState('');
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const box = useRef(null);
  const input = useRef(null);
  const rolesKey = (roles || []).slice().sort().join(',');

  useEffect(() => {
    let alive = true;
    setPeople(null); setError('');
    loadUsers(token, roles).then(list => { if (alive) setPeople(list); }).catch(err => { if (alive) setError(err.message || '名单加载失败'); });
    return () => { alive = false; };
  }, [token, rolesKey]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return undefined;
    const close = e => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open]);

  const chosen = useMemo(() => Array.isArray(value) ? value : (value ? [value] : []), [value]);
  const byName = useMemo(() => Object.fromEntries((people || []).map(p => [p.username, p])), [people]);
  const needle = q.trim().toLowerCase();
  const options = useMemo(() => (people || [])
    .filter(p => !chosen.includes(p.username))
    .filter(p => !needle || (p.display_name || '').toLowerCase().includes(needle) || p.username.toLowerCase().includes(needle)
      || (p.role_label || '').toLowerCase().includes(needle) || (p.bound_warehouse || '').toLowerCase().includes(needle))
    .slice(0, 60), [people, chosen, needle]);
  const limit = single ? 1 : Math.max(1, max);
  const full = chosen.length >= limit;

  const add = username => {
    if (!username || disabled) return;
    const next = single ? [username] : (chosen.includes(username) ? chosen : [...chosen, username]);
    if (!single && next.length > limit) return;
    onChange(next);
    setQ(''); setHi(0);
    if (next.length >= limit) setOpen(false); else input.current?.focus();
  };
  const remove = username => { if (!disabled) onChange(chosen.filter(x => x !== username)); };
  const onKey = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHi(h => Math.min(options.length - 1, h + 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => Math.max(0, h - 1)); }
    else if (e.key === 'Enter') { e.preventDefault(); if (open && options[hi]) add(options[hi].username); else setOpen(true); }
    else if (e.key === 'Escape') { e.preventDefault(); setOpen(false); }
    else if (e.key === 'Backspace' && !q && chosen.length) { remove(chosen[chosen.length - 1]); }
  };
  useEffect(() => { if (hi >= options.length) setHi(0); }, [options.length, hi]);

  return (
    <div className={`up${disabled ? ' up-disabled' : ''}`} ref={box}>
      <div className="up-box" data-no-i18n onClick={() => { if (!disabled && !full) { setOpen(true); input.current?.focus(); } }}>
        {chosen.map(u => (
          <span key={u} className="up-chip" title={u}>
            {byName[u]?.display_name || u}{byName[u]?.role_label ? <small>{byName[u].role_label}</small> : null}
            {!disabled && <button type="button" aria-label={`移除 ${byName[u]?.display_name || u}`} onClick={e => { e.stopPropagation(); remove(u); }}>×</button>}
          </span>
        ))}
        {!full && !disabled && (
          <input ref={input} className="up-input" value={q} role="combobox" aria-expanded={open} aria-autocomplete="list"
            placeholder={chosen.length ? (single ? '' : '再加一个人…') : (placeholder || '输入姓名搜索，点选添加')}
            onChange={e => { setQ(e.target.value); setOpen(true); setHi(0); }} onFocus={() => setOpen(true)} onKeyDown={onKey} />
        )}
        {full && !disabled && !single && <span className="up-hint">最多 {limit} 人</span>}
      </div>
      {open && !full && !disabled && (
        <div className="up-list" role="listbox" data-no-i18n>
          {!people && !error && <div className="up-empty">名单加载中…</div>}
          {error && <div className="up-empty">{error}</div>}
          {people && !options.length && <div className="up-empty">{needle ? '没有叫这个名字的人' : '没有可以选的人'}</div>}
          {options.map((p, i) => (
            <div key={p.username} role="option" aria-selected={i === hi} className={`up-opt${i === hi ? ' on' : ''}`}
              onMouseEnter={() => setHi(i)} onMouseDown={e => { e.preventDefault(); add(p.username); }}>
              <b>{p.display_name}</b>
              <span>{[p.role_label, p.bound_warehouse].filter(Boolean).join(' · ')}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
