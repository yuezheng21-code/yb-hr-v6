import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';

const STATUS = { unread: '未读', read: '待处理', acknowledged: '已接收', in_progress: '处理中', resolved: '已解决' };
const PRIORITY = { low: '低', normal: '普通', high: '高', urgent: '紧急' };

export default function ExceptionTickets({ token }) {
  const toast = useToast();
  const [rows, setRows] = useState([]);
  const [notes, setNotes] = useState({});
  const [busy, setBusy] = useState(false);
  async function reload() {
    setBusy(true);
    try {
      const data = await api('/api/v1/management/reports?folder=inbox', { token });
      setRows((Array.isArray(data) ? data : []).filter(row => row.report_type === 'feedback'));
    } catch (error) { toast(error.message || '读取异常工单失败', 'err'); }
    finally { setBusy(false); }
  }
  useEffect(() => { reload(); }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  async function update(row, status) {
    try {
      await api('/api/v1/management/reports/' + row.id + '/status', {
        method: 'POST', token,
        body: { status, response: notes[row.id] || '' },
      });
      toast(status === 'resolved' ? '工单已解决' : '工单已转处理中');
      await reload();
    } catch (error) { toast(error.message || '更新工单失败', 'err'); }
  }

  return <section className="mz-card" style={{ padding: 16 }}>
    <div className="ab" style={{ justifyContent: 'space-between' }}>
      <div><strong>异常反馈工单</strong><div className="tm" style={{ fontSize: 12, marginTop: 4 }}>只显示分派给当前账号的反馈；受理和处理结论会记录在工单里。</div></div>
      <button className="mz-btn mz-btn-s" onClick={reload} disabled={busy}>刷新</button>
    </div>
    <div style={{ display: 'grid', gap: 10, marginTop: 14 }}>
      {rows.map(row => <article key={row.id} className="mz-card" style={{ padding: 14, margin: 0 }}>
        <div className="ab" style={{ justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
          <strong>#{row.id} · {row.title}</strong><span className="mz-badge">{STATUS[row.status] || row.status}</span>
        </div>
        <div className="tm" style={{ marginTop: 5 }}>{row.scope_label || '未标注人员/仓库'} · {row.author_name} · {row.created_at?.slice(0, 16)} · 优先级 {PRIORITY[row.priority] || row.priority}</div>
        <p style={{ whiteSpace: 'pre-wrap', margin: '10px 0' }}>{row.content}</p>
        {row.response && <div className="tm" style={{ whiteSpace: 'pre-wrap', marginBottom: 8 }}>处理记录：\n{row.response}</div>}
        {row.status !== 'resolved' && <textarea className="fi" rows="2" placeholder="新增处理记录；解决工单时必须填写" value={notes[row.id] || ''} onChange={e => setNotes({ ...notes, [row.id]: e.target.value })} />}
        {row.status !== 'resolved' && <div className="ab" style={{ gap: 8, marginTop: 8 }}>
          {row.status !== 'in_progress' && <button className="mz-btn mz-btn-s" onClick={() => update(row, 'in_progress')}>开始处理</button>}
          <button className="mz-btn mz-btn-primary mz-btn-s" onClick={() => update(row, 'resolved')}>记录结果并解决</button>
        </div>}
      </article>)}
      {!busy && rows.length === 0 && <div className="mz-empty">当前没有分配给你的异常工单</div>}
    </div>
  </section>;
}
