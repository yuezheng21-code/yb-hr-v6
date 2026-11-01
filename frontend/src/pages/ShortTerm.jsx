import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

const A = '/api/v1/short-term';
const de = d => (d ? new Date(d).toLocaleDateString('de-DE') : '—');
const LEVEL = { ok: ['正常', 'ok'], warn: ['注意', 'warn'], critical: ['快到上限', 'bad'], limit: ['已到上限', 'bad'] };

/** 临时用工：短期用工每人每年 70 个工作日（每周做满 5 天的为 3 个月）的计数、申报和提醒。 */
export default function ShortTerm({ token, user }) {
  const toast = useToast();
  const [year, setYear] = useState(new Date().getFullYear());
  const [data, setData] = useState(null);
  const [edit, setEdit] = useState(null);
  const canWrite = ['admin', 'hr'].includes(user?.role);
  const load = () => { setData(null); api(`${A}?year=${year}`, { token }).then(setData).catch(e => toast(e.message, 'err')); };
  useEffect(load, [year]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">临时用工</div>
          <div className="mz-sub">短期用工（kurzfristige Beschäftigung）每人每年最多 70 个工作日——到上限前提醒，到上限后系统拒绝上班打卡</div></div>
        <select className="mz-select" value={year} onChange={e => setYear(Number(e.target.value))}>
          {[0, 1, 2].map(i => new Date().getFullYear() - i).map(y => <option key={y} value={y}>{y}</option>)}
        </select>
      </div>
      <div className="mz-card">
        <p className="mz-muted" style={{ margin: 0, lineHeight: 1.7 }}>
          谁算短期用工：有一份合同类型为「短期用工框架 kurzfristig」的合同（框架协议，最长 1 年；在人事档案 › 合同里建）。
          工作日 = 有上班打卡的日期 + 未被驳回的工时记录日期（同一天只算一次）+ 工人申报的其他雇主天数。
          大多数周做满 5 天的人改按 3 个日历月计。第 50 / 60 / 65 / 70 天给人事发提醒；生成「单次用工合同」时自动填累计天数，超过上限不能生成。
          每年第一次上岗前请让工人书面申报（其他雇主天数、不是以此为生），在这里登记。
        </p>
      </div>
      {data && <ProcessGuide title={`${year} 年短期用工的流程`} page="临时用工 70 天" path="/short-term" token={token} steps={shortTermSteps(data)}
        facts={{ 人数: data.rows.length, 上限天数: data.limit, 已到上限: data.rows.filter(r => r.level === 'limit').length, 快到上限: data.rows.filter(r => r.level === 'critical').length }}
        warnings={data.rows.flatMap(r => r.warnings.map(w => `${r.name}：${w}`)).slice(0, 12)} />}
      {!data ? <Loading /> : !data.rows.length ? <div className="mz-empty">{year} 年没有短期用工合同</div> : (
        <div className="mz-card" style={{ marginTop: 14 }}>
          <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>员工</th><th>框架协议</th><th style={{ textAlign: 'right' }}>本公司</th><th style={{ textAlign: 'right' }}>其他雇主</th>
              <th style={{ textAlign: 'right' }}>合计 / {data.limit}</th><th style={{ textAlign: 'right' }}>剩余</th><th>状态</th><th>最后一天</th><th>提醒</th><th /></tr></thead>
            <tbody>{data.rows.map(r => (
              <tr key={r.employee_id}>
                <td>{r.name} <span className="mz-muted">{r.emp_no}</span></td>
                <td className="mz-muted">{de(r.framework_from)} – {de(r.framework_to)}</td>
                <td style={{ textAlign: 'right' }}>{r.own_days}</td>
                <td style={{ textAlign: 'right' }}>{r.declared ? r.prior_days : '—'}</td>
                <td style={{ textAlign: 'right', fontWeight: 600 }}>
                  {r.total}
                  <div className="st-bar"><i style={{ width: `${Math.min(100, r.total / data.limit * 100)}%`, background: r.level === 'ok' ? 'var(--gn)' : r.level === 'warn' ? 'var(--am, #c98a1b)' : 'var(--rd)' }} /></div>
                </td>
                <td style={{ textAlign: 'right' }}>{r.three_month_end ? `至 ${de(r.three_month_end)}` : r.remaining}</td>
                <td><span className={`mj-tag ${LEVEL[r.level][1]}`}>{LEVEL[r.level][0]}</span></td>
                <td className="mz-muted">{de(r.last_day)}</td>
                <td>{r.warnings.map((w, i) => <div key={i} className="mz-muted" style={{ fontSize: 12 }}>{w}</div>)}</td>
                <td>{canWrite && <button className="mz-btn mz-btn-s" onClick={() => setEdit(r)}>{r.declared ? '修改申报' : '登记申报'}</button>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        </div>
      )}
      {edit && <Declaration row={edit} year={year} token={token} toast={toast} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />}
    </div>
  );
}

function shortTermSteps(data) {
  const rows = data.rows;
  const undeclared = rows.filter(r => !r.declared).length;
  const warn = rows.filter(r => r.level === 'warn').length, critical = rows.filter(r => r.level === 'critical').length, limit = rows.filter(r => r.level === 'limit').length;
  return [
    { label: '签框架协议', sub: `${rows.length} 人`, state: rows.length ? 'done' : 'cur', help: '在「人事档案 › 合同」给工人建一份「短期用工框架 kurzfristig」合同（最长 1 年）。有了它，这个人才出现在这里。' },
    { label: '书面申报', sub: undeclared ? `${undeclared} 人未申报` : '全部已申报', state: undeclared ? 'bad' : rows.length ? 'done' : 'todo', help: '每年第一次上岗前让工人填申报表：今年在其他雇主做了几天、不是以此为生。点「登记申报」录进来。没有申报不能证明 70 天没超。' },
    { label: '上班计数', sub: `${rows.reduce((a, r) => a + r.own_days, 0)} 天`, state: rows.length ? 'done' : 'todo', help: '打卡日期和工时记录自动计数，同一天只算一次；每周做满 5 天的人改按 3 个日历月计。不用手工填。' },
    { label: '到期提醒', sub: critical ? `${critical} 人快到上限` : warn ? `${warn} 人注意` : '无', state: critical ? 'jam' : warn ? 'cur' : 'done', help: '第 50 / 60 / 65 / 70 天系统给人事发消息。快到上限的人提前安排替换，或改签 Minijob / 正式合同。' },
    { label: '到上限', sub: limit ? `${limit} 人已到上限` : '', state: limit ? 'bad' : 'todo', help: '到 70 天（或 3 个月）系统拒绝打卡：停止派工，或改签 Minijob / 正式合同——新合同自动结束框架协议，之后按正常社保缴费。' },
  ];
}

function Declaration({ row, year, token, toast, onClose, onSaved }) {
  const [v, setV] = useState({ prior_days: row.prior_days || 0, not_professional: row.not_professional, status_note: row.status_note || '', declared_on: row.declared_on || new Date().toISOString().slice(0, 10) });
  const save = async () => {
    try {
      await api(`${A}/${row.employee_id}/${year}`, { method: 'PUT', token, body: { ...v, prior_days: Number(v.prior_days) || 0 } });
      toast('已登记', 'ok'); onSaved();
    } catch (e) { toast(e.message, 'err'); }
  };
  return (
    <Modal title={`${year} 年申报 · ${row.name}`} onClose={onClose}
      footer={<><button className="mz-btn" onClick={onClose}>取消</button><button className="mz-btn mz-btn-p" onClick={save}>保存</button></>}>
      <div className="cb-form">
        <label>今年在其他雇主那里做过的短期用工天数<input className="mz-input" type="number" min="0" value={v.prior_days} onChange={e => setV(p => ({ ...p, prior_days: e.target.value }))} /></label>
        <label>申报日期<input className="mz-input" type="date" value={v.declared_on} onChange={e => setV(p => ({ ...p, declared_on: e.target.value }))} /></label>
        <label className="cb-wide">身份（说明为什么不是以此为生）<input className="mz-input" value={v.status_note} placeholder="例：在校学生 / 退休 / 有全职主业" onChange={e => setV(p => ({ ...p, status_note: e.target.value }))} /></label>
        <label className="cb-wide" style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
          <input type="checkbox" checked={v.not_professional} onChange={e => setV(p => ({ ...p, not_professional: e.target.checked }))} />
          工人书面确认：不是以此为生（nicht berufsmäßig）——例如登记失业、靠打零工生活的人不能按短期用工
        </label>
        <p className="mz-muted cb-wide">请把工人签字的申报表扫描存进人事档案。申报不实时，社保机构可能追缴社保。</p>
      </div>
    </Modal>
  );
}
