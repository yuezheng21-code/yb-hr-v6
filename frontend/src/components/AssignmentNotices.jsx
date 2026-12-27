import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { saveFile } from '../pages/PersonnelFile.jsx';

const cell = { padding: '10px 12px', borderBottom: '1px solid var(--bd)', verticalAlign: 'top' };
const day = () => { const n = new Date(); return [n.getFullYear(), String(n.getMonth() + 1).padStart(2, '0'), String(n.getDate()).padStart(2, '0')].join('-'); };

/** What saving a placement says about the notice (backend assignment_notice.after_saving). */
export const NOTICE_AFTER_SAVING = {
  sent: '派遣通知已自动发给本人',
  no_address: '派遣通知还没发出：客户没有完整的地址，请财务在「财务 › 客户」里补上',
  no_entity_address: '派遣通知还没发出：借入公司没有完整的地址，请管理员在「集团公司与内部结算」里补上',
  no_account: '派遣通知发不出：本人没有能用的登录账号，请人事在「派遣通知」里打印德文通知，开工前交给本人签收',
};

function State({ row }) {
  if (row.state === 'sent' || row.state === 'paper') {
    return <div>
      <span className="mz-tag" style={{ color: 'var(--ok, #2e7d32)' }}>{row.state === 'sent' ? '已发给本人' : '已书面交给本人'}</span>
      <div className="mz-muted" style={{ marginTop: 4 }}>{row.given_on}{row.state === 'sent' && <> · <span>{row.read_at ? '已读' : '还没读'}</span></>}</div>
      {row.late && <div style={{ color: 'var(--rd, #c0392b)', fontSize: 12 }}>晚了：派遣已经开始</div>}
    </div>;
  }
  return <div>
    <span className="mz-tag" style={{ color: 'var(--rd, #c0392b)' }}>{row.state === 'waiting' ? '一小时内自动发' : '还没通知'}</span>
    {row.state === 'no_address' && <div className="mz-muted" style={{ marginTop: 4 }}>客户没有完整的地址</div>}
    {row.state === 'no_account' && <div className="mz-muted" style={{ marginTop: 4 }}>本人没有能用的登录账号</div>}
    {row.late && <div style={{ color: 'var(--rd, #c0392b)', fontSize: 12 }}>晚了：派遣已经开始</div>}
  </div>;
}

/** 派遣通知（AÜG § 11）：每次派遣前，本人知不知道自己派到哪家公司、地址是什么。只给人事和管理员看。 */
export default function AssignmentNotices({ token, version, style }) {
  const [rows, setRows] = useState(null);
  const [handing, setHanding] = useState(null);       // { key, given_on }: the notice was handed over on paper
  const [error, setError] = useState('');
  const load = useCallback(() => api('/api/v1/staffing/assignment-notices', { token }).then(list => { setRows(list || []); setError(''); })
    .catch(err => { setRows([]); setError(err.message || '读取派遣通知失败'); }), [token]);
  useEffect(() => { load(); }, [load, version]);
  const print = row => saveFile(`/api/v1/staffing/assignment-notices/${row.source}/${row.source_id}/pdf`, token, `Einsatzmitteilung_${row.emp_no}_${row.start}.pdf`)
    .then(() => setError('')).catch(err => setError(err.message || '打印失败'));
  const record = async row => {
    try { await api(`/api/v1/staffing/assignment-notices/${row.source}/${row.source_id}/handed`, { method: 'POST', token, body: { given_on: handing.given_on } }); setHanding(null); await load(); }
    catch (err) { setError(err.message || '登记失败'); }
  };
  if (rows === null) return null;
  const open = rows.filter(r => !['sent', 'paper'].includes(r.state)).length;
  return (
    <section style={style}>
      <h2 style={{ margin: '0 0 5px', color: 'var(--tx)', fontSize: 17 }}>派遣通知</h2>
      <p style={{ margin: '0 0 14px', color: 'var(--tx2)', fontSize: 12 }}>
        每次派遣前，系统自动把客户的公司名称、地址和开始日期发给本人（德文，附本人语言的翻译）；客户、地址、地点或开始日期变了会再发。没有登录账号的人，请打印德文通知，开工前交给本人签收，再在这里登记。
      </p>
      {error && <div role="alert" style={{ color: '#a43521', marginBottom: 10 }}>{error}</div>}
      {rows.length === 0 ? <div className="mz-empty">现在没有派遣中的员工。</div> : <>
        {open > 0 && <div style={{ color: '#a43521', marginBottom: 10, fontSize: 13 }}><span>还没通知到的派遣：</span><b>{open}</b></div>}
        <div style={{ overflowX: 'auto', border: '1px solid var(--bd)', borderRadius: 12 }}>
          <table style={{ width: '100%', minWidth: 820, borderCollapse: 'collapse', fontSize: 13 }}>
            <thead><tr>{['人员', '客户公司和地址', '开始', '通知', ''].map((h, i) => <th key={i} style={{ textAlign: 'left', padding: '10px 12px', background: 'var(--bg)', color: 'var(--tx2)', borderBottom: '1px solid var(--bd)', whiteSpace: 'nowrap' }}>{h}</th>)}</tr></thead>
            <tbody>{rows.map(row => {
              const key = `${row.source}:${row.source_id}`;
              return <tr key={key}>
                <td style={{ ...cell, whiteSpace: 'nowrap' }}><b>{row.employee_name}</b><div className="mz-muted">{row.emp_no}</div></td>
                <td style={cell}>{row.hirer}<div className="mz-muted">{row.address || '—'}</div></td>
                <td style={{ ...cell, whiteSpace: 'nowrap' }}>{row.start}</td>
                <td style={{ ...cell, whiteSpace: 'nowrap' }}><State row={row} /></td>
                <td style={cell}>{row.address && <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                  <button type="button" className="mz-btn mz-btn-s" onClick={() => print(row)}>打印德文通知</button>
                  {!['sent', 'paper'].includes(row.state) && (handing?.key === key
                    ? <>
                      <input className="mz-input" style={{ width: 150 }} type="date" max={day()} aria-label="交给本人的日期" value={handing.given_on}
                        onChange={e => setHanding({ key, given_on: e.target.value })} />
                      <button type="button" className="mz-btn mz-btn-s mz-btn-p" disabled={!handing.given_on} onClick={() => record(row)}>保存</button>
                      <button type="button" className="mz-link" onClick={() => setHanding(null)}>取消</button>
                    </>
                    : <button type="button" className="mz-btn mz-btn-s" onClick={() => setHanding({ key, given_on: day() })}>已书面交给本人</button>)}
                </div>}</td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      </>}
    </section>
  );
}
