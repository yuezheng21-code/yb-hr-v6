import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { uiText } from '../i18n/uiText.js';

// 职位表 (docs/花名册主数据与出入口.md, decision A): positions are picked from the list everywhere — roster, talent hire,
// contracts, 调岗. Loaded once per page load from the org metadata.
let cache = null;
export function loadPositions(token) {
  if (!cache) cache = api('/api/v1/org/meta', { token }).then(m => m.positions || []).catch(err => { cache = null; throw err; });
  return cache;
}
export function usePositions(token) {
  const [list, setList] = useState([]);
  useEffect(() => { let alive = true; loadPositions(token).then(l => { if (alive) setList(l); }).catch(() => {}); return () => { alive = false; }; }, [token]);
  return list;
}

const TIERS = [['office', '办公室序列'], ['region', '片区序列'], ['site', '现场序列']];

/** A select of the listed positions grouped by tier; a value written before the list stays selectable (until merged). */
export default function PositionSelect({ token, value, onChange, className = 'mz-select', required = false, emptyLabel = '选择职位', allowEmpty = true }) {
  const list = usePositions(token);
  return (
    <select className={className} required={required} value={value || ''} onChange={e => onChange(e.target.value, list.find(p => p.name === e.target.value))}>
      {allowEmpty && <option value="">{emptyLabel}</option>}
      {TIERS.map(([tier, label]) => {
        const rows = list.filter(p => p.tier === tier);
        return rows.length ? <optgroup key={tier} label={uiText(label)}>{rows.map(p => <option key={p.id} value={p.name}>{p.name}{p.name_de ? ` · ${p.name_de}` : ''}</option>)}</optgroup> : null;
      })}
      {value && !list.some(p => p.name === value) && <option value={value}>{value}</option>}
    </select>
  );
}
