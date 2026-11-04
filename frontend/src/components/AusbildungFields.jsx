import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api.js';
import UserPicker from './UserPicker.jsx';

/**
 * Extra fields of a Berufsausbildungsvertrag in the 「签订合同」 drawer of the personnel file (contract type "ausbildung").
 * f / setF are the drawer's form state; numbers are stored as numbers so the drawer can submit them as they are.
 * The server checks everything again (BBiG / JArbSchG) and answers with the norm when something is not allowed.
 */
export const OCCUPATIONS = [
  { name: 'Fachlagerist/in', months: 24 }, { name: 'Fachkraft für Lagerlogistik', months: 36 },
  { name: 'Personaldienstleistungskaufmann/-frau', months: 36 }, { name: 'Kaufmann/-frau für Büromanagement', months: 36 },
];

export function addMonths(iso, n) {
  const [y, m, d] = iso.split('-').map(Number);
  const t = new Date(Date.UTC(y, m - 1 + n, 1));
  const last = new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth() + 1, 0)).getUTCDate();
  t.setUTCDate(Math.min(d, last));
  return t.toISOString().slice(0, 10);
}
/** last day of a period of n months: 2026-08-01 + 36 → 2029-07-31 */
export function periodEnd(iso, n) {
  const t = new Date(addMonths(iso, n) + 'T00:00:00Z');
  t.setUTCDate(t.getUTCDate() - 1);
  return t.toISOString().slice(0, 10);
}
const ageOn = (birth, day) => {
  if (!birth || !day) return null;
  const [by, bm, bd] = birth.split('-').map(Number); const [y, m, d] = day.split('-').map(Number);
  return y - by - ((m < bm || (m === bm && d < bd)) ? 1 : 0);
};
const num = v => (v === '' || v == null ? '' : Number(v));

export function AusbildungFields({ f, setF, token, emp }) {
  const [mav, setMav] = useState(null);
  const [fullTime, setFullTime] = useState(40);
  useEffect(() => {
    api('/api/v1/ausbildung/mav', { token })
      .then(r => { setMav(r.table); if (Number(r.fulltime_hours) > 0) setFullTime(Number(r.fulltime_hours)); })
      .catch(() => setMav({}));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const entryTouched = useRef(false);   // HR typed an entry year: stop following the start date
  const prevFloors = useRef(null);      // minimums the allowances were last prefilled with
  const months = Number(f.training_months) || 36;
  const credited = Math.max(0, Math.floor(Number(f.credited_months) || 0));
  const firstYear = Math.floor(credited / 12) + 1;                       // training year this contract starts in
  const years = Math.ceil((credited + months) / 12) - firstYear + 1;     // one amount per training year of this contract
  const origin = f.start_date ? addMonths(f.start_date, -credited) : '';  // when the training began (§§ 7, 8 BBiG)
  const derivedEntry = Number(origin.slice(0, 4)) || '';
  const entry = Number(f.entry_year) || derivedEntry;
  const weekly = Number(f.weekly_hours) || 0;
  const partTime = weekly > 0 && weekly < fullTime - 1e-9;               // Teilzeitausbildung (§ 7a BBiG)
  const share = partTime ? weekly / fullTime : 1;
  const regular = (OCCUPATIONS.find(o => o.name === f.training_occupation) || {}).months || 42;
  const maxMonths = partTime ? Math.min(63, Math.ceil(regular * 1.5)) : 48;
  const row = mav ? mav[entry] || mav[String(entry)] : null;
  // statutory minimum per amount (§ 17 Abs. 2 BBiG), cut pro rata in part-time (§ 17 Abs. 5 BBiG), rounded up to the cent
  const floors = row ? Array.from({ length: years }, (_, i) => Math.ceil(row[Math.min(firstYear - 1 + i, row.length - 1)] * share * 100 - 1e-6) / 100) : null;
  const floorsKey = floors ? floors.join(',') : '';
  const age = ageOn(emp.birth_date, f.start_date);
  const set = (patch) => setF(p => ({ ...p, ...patch }));

  // first time the type is "ausbildung": statutory defaults; later the end date follows start + months
  useEffect(() => {
    setF(p => ({
      ...p, hourly_rate: '', vacation_days: p.vacation_days === 20 ? '' : p.vacation_days,
      training_months: p.training_months || 36, trainer_aevo: p.trainer_aevo ?? false, tarif_bound: p.tarif_bound ?? false,
      notice_period: p.notice_period && p.notice_period.startsWith('4 Wochen zum') ? 'nach § 22 BBiG' : p.notice_period,
    }));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!f.start_date) return;
    set({ end_date: periodEnd(f.start_date, months), probation_end: f.probation_end && f.probation_end <= periodEnd(f.start_date, 4) && f.probation_end >= periodEnd(f.start_date, 1) ? f.probation_end : periodEnd(f.start_date, 4) });
  }, [f.start_date, months]); // eslint-disable-line react-hooks/exhaustive-deps
  // the entry year follows start − credited months until HR types one (§ 17 Abs. 2 BBiG: the year the training began)
  useEffect(() => {
    if (!entryTouched.current && derivedEntry && Number(f.entry_year) !== derivedEntry) set({ entry_year: derivedEntry });
  }, [derivedEntry]); // eslint-disable-line react-hooks/exhaustive-deps
  // allowances: empty fields and fields still showing the previous minimum follow the new minimum; typed amounts stay
  useEffect(() => {
    const cur = Array.isArray(f.allowance_by_year) ? f.allowance_by_year : [];
    const prev = prevFloors.current;
    prevFloors.current = floors;
    const next = Array.from({ length: years }, (_, i) => {
      const v = cur[i];
      if (v === undefined || v === '') return floors ? floors[i] : '';
      if (floors && prev && prev[i] !== undefined && Number(v) === prev[i]) return floors[i];
      return v;
    });
    if (next.length !== cur.length || next.some((v, i) => v !== cur[i])) set({ allowance_by_year: next });
  }, [years, floorsKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const allowances = Array.isArray(f.allowance_by_year) ? f.allowance_by_year : [];
  const below = allowances.map((v, i) => !!floors && v !== '' && Number(v) < floors[i] - 0.004);
  const entryWrong = derivedEntry && entry && entry !== derivedEntry;
  const two = (a, b) => <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>{a}{b}</div>;
  const fmt = (n) => (Number.isInteger(n) ? String(n) : n.toFixed(2));
  return (
    <div className="mz-card" style={{ margin: '4px 0 12px', padding: 12 }}>
      <div className="mz-section" style={{ marginTop: 0 }}>培训合同（Berufsausbildungsvertrag）</div>
      {two(
        <div className="mz-field"><label>培训职业 *</label>
          <input className="mz-input" list="ausb-occupations" value={f.training_occupation || ''} placeholder="从列表选，或直接输入"
            onChange={e => { const o = OCCUPATIONS.find(x => x.name === e.target.value); set({ training_occupation: e.target.value, ...(o ? { training_months: o.months } : {}) }); }} />
          <datalist id="ausb-occupations">{OCCUPATIONS.map(o => <option key={o.name} value={o.name}>{o.months} 个月</option>)}</datalist></div>,
        <div className="mz-field"><label>这份合同的培训期（月）*</label>
          <input className="mz-input" type="number" min="12" max={maxMonths} list="ausb-months" value={f.training_months ?? ''}
            onChange={e => set({ training_months: num(e.target.value) })} />
          <datalist id="ausb-months">{[...new Set([24, 36, 42, ...(partTime ? [Math.min(maxMonths, Math.ceil(regular / share))] : [])])].sort((a, b) => a - b).map(m => <option key={m} value={m}>{m} 个月</option>)}</datalist>
          <span className="mz-hint">{partTime
            ? `Teilzeit：按比例延长，最多 ${maxMonths} 个月（全日制 ${regular} 个月 × 1.5，§ 7a Abs. 2 BBiG）`
            : '一般 24 / 36 / 42 个月；缩短 / 延长要有 IHK 批准（§ 8 BBiG），最多 48 个月'}</span></div>)}
      {two(
        <div className="mz-field"><label>已完成 / 已认可的培训月数（没有就空着）</label>
          <input className="mz-input" type="number" min="0" max="47" value={f.credited_months ?? ''} placeholder="0"
            onChange={e => set({ credited_months: num(e.target.value) })} />
          <span className="mz-hint">{credited
            ? `换培训企业 / IHK 认可缩短（§§ 7, 8 BBiG）：培训从 ${origin.slice(5, 7)}/${origin.slice(0, 4)} 算起，这份合同从第 ${firstYear} 培训年开始，津贴在原来的周年日上涨`
            : '在别的企业已经培训过（换培训企业）或 IHK 认可缩短时填：培训年和最低津贴按原来的开始日期算'}</span></div>,
        <div className="mz-field"><label>入学年份（决定法定最低津贴）</label>
          <input className="mz-input" type="number" value={f.entry_year || ''}
            style={entryWrong ? { borderColor: 'var(--bad)' } : undefined}
            onChange={e => { entryTouched.current = true; set({ entry_year: num(e.target.value) }); }} />
          {entryWrong
            ? <span className="mz-hint" style={{ color: 'var(--bad)' }}>
              应为 {derivedEntry}（{credited ? `开始日期往前 ${credited} 个月` : '没有已完成的月数 = 合同开始年份'}，§ 17 Abs. 2 BBiG），保存时会被拒绝。
              <button type="button" className="mz-link" onClick={() => { entryTouched.current = false; set({ entry_year: derivedEntry }); }}>改回 {derivedEntry}</button></span>
            : <span className="mz-hint">按开始日期{credited ? `往前 ${credited} 个月` : ''}自动填</span>}</div>)}
      {two(
        <div className="mz-field"><label>职业学校每周天数</label>
          <input className="mz-input" type="number" step="0.5" min="0" max="5" value={f.school_days_per_week ?? ''} onChange={e => set({ school_days_per_week: num(e.target.value) })} />
          <span className="mz-hint">上课时间算培训时间（§ 15 BBiG）、照付津贴，工时账户按天数自动抵扣，不会变成负工时</span></div>,
        <div className="mz-field"><label>每周培训时间</label>
          <div className="mz-input" style={{ display: 'flex', alignItems: 'center', background: 'transparent' }}>
            {weekly ? `${fmt(weekly)} / ${fmt(fullTime)} 小时 · ${partTime ? `Teilzeit ${Math.round(share * 100)} %` : '全日制'}` : '在下面「每周培训时间」填'}</div>
          <span className="mz-hint">{partTime
            ? `Teilzeitausbildung（§ 7a BBiG）：法定最低津贴按 ${Math.round(share * 100)} % 折算（§ 17 Abs. 5 BBiG）；每周至少 ${fmt(fullTime / 2)} 小时`
            : `少于 ${fmt(fullTime)} 小时 = Teilzeit，最多可减少 50 %（§ 7a Abs. 1 BBiG）`}</span></div>)}
      <label className="mz-switch">受集体合同约束（tarifgebunden），津贴按集体合同支付<input type="checkbox" checked={!!f.tarif_bound} onChange={e => set({ tarif_bound: e.target.checked })} /></label>
      {f.tarif_bound && <div className="mz-field"><label>集体合同名称 *（Tarifvertrag）</label>
        <input className="mz-input" value={f.tariff_name || ''} placeholder="例如 TV Ausbildung … NRW" onChange={e => set({ tariff_name: e.target.value })} />
        <span className="mz-hint">只有企业确实受这份集体合同约束（会员或普遍适用，§ 3 Abs. 1 TVG）时，按集体合同支付才可以低于法定最低标准（§ 17 Abs. 3 BBiG）：保存时只提醒、不拦，请把津贴表存档</span></div>}
      <div className="mz-field"><label>每个培训年的月津贴（€ 税前）*</label>
        <div style={{ display: 'grid', gridTemplateColumns: `repeat(${Math.min(years, 6)}, 1fr)`, gap: 8 }}>
          {allowances.map((v, i) => (
            <div key={i}>
              <input className="mz-input" type="number" step="any" value={v}
                style={below[i] ? { borderColor: f.tarif_bound ? 'var(--warn)' : 'var(--bad)' } : undefined}
                onChange={e => set({ allowance_by_year: allowances.map((x, j) => (j === i ? num(e.target.value) : x)) })} />
              <span className="mz-hint" style={below[i] ? { color: f.tarif_bound ? 'var(--warn)' : 'var(--bad)' } : undefined}>
                第 {firstYear + i} 年{floors ? ` · 最低 ${fmt(floors[i])} €` : ''}</span>
            </div>
          ))}
        </div>
        {mav && !row && <span className="mz-hint" style={{ color: 'var(--warn)' }}>最低津贴表里没有 {entry} 年：请管理员在「学徒 / Ausbildung」页补上（保存时只提醒，不拦）</span>}
        {floors && <button type="button" className="mz-link" onClick={() => set({ allowance_by_year: floors.slice() })}>按法定最低标准填</button>}
        <span className="mz-hint">不能低于入学年份的法定最低标准（§ 17 Abs. 2 BBiG{partTime ? '，Teilzeit 按比例 § 17 Abs. 5' : ''}），每年都要涨；受集体合同约束时按集体合同（§ 17 Abs. 3 BBiG）；不受约束时一般不低于行业集体合同的 80 %（问 IHK）。学徒不适用最低工资，也不按小时发工资——时薪不用填。</span>
      </div>
      <div className="mz-field"><label>带教人（Ausbilder/in，要有在职账号）</label>
        <UserPicker token={token} single value={f.trainer_username ? [f.trainer_username] : []} onChange={v => set({ trainer_username: v[0] || '' })} placeholder="输入姓名，选一位同事" /></div>
      <label className="mz-switch">带教人已通过 AEVO 带教资格考试<input type="checkbox" checked={!!f.trainer_aevo} onChange={e => set({ trainer_aevo: e.target.checked })} /></label>
      {two(
        <div className="mz-field"><label>已交 IHK 登记的日期（还没交就空着）</label>
          <input className="mz-input" type="date" value={f.ihk_registered_at || ''} onChange={e => set({ ihk_registered_at: e.target.value })} /></div>,
        age !== null && age < 18
          ? <div className="mz-field"><label>入职体检日期 *（未成年人，§ 32 JArbSchG）</label>
            <input className="mz-input" type="date" value={f.health_exam_initial_at || ''} onChange={e => set({ health_exam_initial_at: e.target.value })} /></div>
          : <div />)}
      <div className="mz-hint">
        结束日期 = 开始日期 + 培训期（已自动算好）；试用期默认 4 个月，只能 1–4 个月（§ 20 BBiG）。
        {age === null ? ' 员工出生日期没填：先在「个人信息」补上，系统才能检查未成年人规则。' : age < 18 ? ` 未成年（开始时 ${age} 岁）：每周最多 40 小时、每天 8 小时、5 天工作周，年假按 JArbSchG（留空自动按法定最低算）。` : ' 年假留空 = 按法定最低（24 个 Werktage 折算）。'}
        {f.start_date && f.start_date > new Date().toISOString().slice(0, 10) ? ' 开始日期在以后：在那之前照旧按现在的合同发工资，到开始那天系统自动改成按月发津贴。' : ''}
        保存后到「学徒 / Ausbildung」页登记 IHK、上传培训计划、每月检查培训记录。
      </div>
    </div>
  );
}
