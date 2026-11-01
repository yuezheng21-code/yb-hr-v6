import { useEffect, useState } from 'react';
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
  useEffect(() => { api('/api/v1/ausbildung/mav', { token }).then(r => setMav(r.table)).catch(() => setMav({})); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const months = Number(f.training_months) || 36;
  const years = Math.ceil(months / 12);
  const entry = Number(f.entry_year) || Number((f.start_date || '').slice(0, 4));
  const minimum = mav ? mav[entry] || mav[String(entry)] : null;
  const age = ageOn(emp.birth_date, f.start_date);
  const set = (patch) => setF(p => ({ ...p, ...patch }));

  // first time the type is "ausbildung": statutory defaults; later the end date follows start + months
  useEffect(() => {
    setF(p => ({
      ...p, hourly_rate: '', vacation_days: p.vacation_days === 20 ? '' : p.vacation_days,
      training_months: p.training_months || 36, trainer_aevo: p.trainer_aevo ?? false,
      entry_year: p.entry_year || Number((p.start_date || '').slice(0, 4)),
      notice_period: p.notice_period && p.notice_period.startsWith('4 Wochen zum') ? 'nach § 22 BBiG' : p.notice_period,
    }));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!f.start_date) return;
    set({ end_date: periodEnd(f.start_date, months), probation_end: f.probation_end && f.probation_end <= periodEnd(f.start_date, 4) && f.probation_end >= periodEnd(f.start_date, 1) ? f.probation_end : periodEnd(f.start_date, 4) });
  }, [f.start_date, months]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const cur = Array.isArray(f.allowance_by_year) ? f.allowance_by_year : [];
    if (cur.length === years && cur.every(v => v !== '')) return;
    set({ allowance_by_year: Array.from({ length: years }, (_, i) => cur[i] ?? (minimum ? minimum[Math.min(i, minimum.length - 1)] : '')) });
  }, [years, minimum]); // eslint-disable-line react-hooks/exhaustive-deps

  const allowances = Array.isArray(f.allowance_by_year) ? f.allowance_by_year : [];
  const below = allowances.map((v, i) => minimum && v !== '' && Number(v) < minimum[Math.min(i, minimum.length - 1)]);
  const two = (a, b) => <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>{a}{b}</div>;
  return (
    <div className="mz-card" style={{ margin: '4px 0 12px', padding: 12 }}>
      <div className="mz-section" style={{ marginTop: 0 }}>培训合同（Berufsausbildungsvertrag）</div>
      {two(
        <div className="mz-field"><label>培训职业 *</label>
          <input className="mz-input" list="ausb-occupations" value={f.training_occupation || ''} placeholder="从列表选，或直接输入"
            onChange={e => { const o = OCCUPATIONS.find(x => x.name === e.target.value); set({ training_occupation: e.target.value, ...(o ? { training_months: o.months } : {}) }); }} />
          <datalist id="ausb-occupations">{OCCUPATIONS.map(o => <option key={o.name} value={o.name}>{o.months} 个月</option>)}</datalist></div>,
        <div className="mz-field"><label>培训期（月）*</label>
          <select className="mz-select" value={months} onChange={e => set({ training_months: Number(e.target.value) })}>
            {[...new Set([24, 36, 42, months])].sort((a, b) => a - b).map(m => <option key={m} value={m}>{m} 个月（{m / 12} 年）</option>)}
          </select><span className="mz-hint">缩短 / 延长要有 IHK 批准（§ 8 BBiG）</span></div>)}
      {two(
        <div className="mz-field"><label>入学年份（决定法定最低津贴）</label>
          <input className="mz-input" type="number" value={f.entry_year || ''} onChange={e => set({ entry_year: num(e.target.value) })} /></div>,
        <div className="mz-field"><label>职业学校每周天数</label>
          <input className="mz-input" type="number" step="0.5" min="0" max="5" value={f.school_days_per_week ?? ''} onChange={e => set({ school_days_per_week: num(e.target.value) })} />
          <span className="mz-hint">上课时间算工作时间、照付津贴</span></div>)}
      <div className="mz-field"><label>每个培训年的月津贴（€ 税前）*</label>
        <div style={{ display: 'grid', gridTemplateColumns: `repeat(${years}, 1fr)`, gap: 8 }}>
          {allowances.map((v, i) => (
            <div key={i}>
              <input className="mz-input" type="number" step="any" value={v} style={below[i] ? { borderColor: 'var(--bad)' } : undefined}
                onChange={e => set({ allowance_by_year: allowances.map((x, j) => (j === i ? num(e.target.value) : x)) })} />
              <span className="mz-hint" style={below[i] ? { color: 'var(--bad)' } : undefined}>第 {i + 1} 年{minimum ? ` · 最低 ${minimum[Math.min(i, minimum.length - 1)]} €` : ''}</span>
            </div>
          ))}
        </div>
        {mav && !minimum && <span className="mz-hint" style={{ color: 'var(--warn)' }}>最低津贴表里没有 {entry} 年：请管理员在「学徒 / Ausbildung」页补上（保存时只提醒，不拦）</span>}
        {minimum && <button type="button" className="mz-link" onClick={() => set({ allowance_by_year: Array.from({ length: years }, (_, i) => minimum[Math.min(i, minimum.length - 1)]) })}>按法定最低标准填</button>}
        <span className="mz-hint">不能低于入学年份的法定最低标准（§ 17 Abs. 2 BBiG），每年都要涨；不受集体合同约束时一般不低于行业集体合同的 80 %（问 IHK）。学徒不适用最低工资，也不按小时发工资——时薪不用填。</span>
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
        保存后到「学徒 / Ausbildung」页登记 IHK、上传培训计划、每月检查培训记录。
      </div>
    </div>
  );
}
