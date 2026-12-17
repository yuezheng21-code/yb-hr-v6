import ManagementReviews from '../components/ManagementReviews.jsx';
import { useCallback, useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { hasPermission } from '../services/permissions.js';
import { Loading } from '../components/Spinner.jsx';
import { useToast } from '../context/ToastContext.jsx';

const M = '/api/v1/management';
const TYPE_LABEL = { weekly: '周报', monthly: '月报', ad_hoc: '临时汇报', notice: '通告', feedback: '工人反馈' };
const STATUS_LABEL = { unread: '未读', read: '已读', acknowledged: '已确认', in_progress: '处理中', resolved: '已解决' };
const PRIORITY_LABEL = { low: '低', normal: '普通', high: '高', urgent: '紧急' };

export default function ManagementReports({ token, user }) {
  const [folder, setFolder] = useState('inbox');
  const [type, setType] = useState('weekly');
  const [recipients, setRecipients] = useState([]);
  const [selected, setSelected] = useState([]);
  const [reports, setReports] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [priority, setPriority] = useState('normal');
  const [scope, setScope] = useState('');
  const [periodStart, setPeriodStart] = useState('');
  const [periodEnd, setPeriodEnd] = useState('');
  const toast = useToast();

  const loadReports = useCallback(async (view = folder) => {
    try {
      const rows = await api(M + '/reports?folder=' + view, { token });
      setReports(rows);
    } catch (e) { setReports([]); toast(e.message, 'err'); }
    finally { setLoading(false); }
  }, [token, folder]);

  const loadRecipients = useCallback(async (nextType = type) => {
    if (!hasPermission(user, 'management.report.write')) return;   // readers have no form to pick recipients for; the request was refused
    try {
      const rows = await api(M + '/report-recipients?report_type=' + nextType, { token });
      setRecipients(rows);
      setSelected(rows.map(row => row.id));
    } catch (e) { setRecipients([]); setSelected([]); }
  }, [token, type, user]);

  useEffect(() => { loadReports(); }, [loadReports]);
  useEffect(() => { loadRecipients(type); }, [loadRecipients, type]);

  const toggleRecipient = (id) => setSelected(current =>
    current.includes(id) ? current.filter(value => value !== id) : [...current, id]
  );

  const submit = async (event) => {
    event.preventDefault();
    if (!selected.length) { toast('请至少选择一个收件人', 'err'); return; }
    setSaving(true);
    try {
      await api(M + '/reports', { method: 'POST', token, body: {
        report_type: type, title, content, priority, scope_label: scope || null,
        recipient_user_ids: selected,
        period_start: ['weekly', 'monthly'].includes(type) ? periodStart || null : null,
        period_end: ['weekly', 'monthly'].includes(type) ? periodEnd || null : null,
      }});
      setTitle(''); setContent(''); setScope('');
      toast('已提交并发送', 'ok');
      setFolder('outbox');
      await loadReports('outbox');
    } catch (e) { toast(e.message, 'err'); }
    finally { setSaving(false); }
  };

  const mark = async (row, status) => {
    const response = status === 'acknowledged' ? window.prompt('确认意见（可留空）') : null;
    if (status === 'acknowledged' && response === null) return;
    try {
      await api(M + '/reports/' + row.id + '/status', {
        method: 'POST', token, body: { status, response: response || null },
      });
      await loadReports();
    } catch (e) { toast(e.message, 'err'); }
  };

  return (
    <div className="mz">
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap' }}>
        <div>
          <h2 style={{ margin: 0 }}>管理汇报与通告</h2>
          <div className="tm" style={{ marginTop: 6 }}>收件人由组织岗位和仓库/区域范围控制；工人反馈只进入对应班组管理链。</div>
        </div>
        <div className="ab">
          <button className={'mz-btn mz-btn-s ' + (folder === 'inbox' ? 'mz-btn-primary' : '')} onClick={() => setFolder('inbox')}>收件箱</button>
          <button className={'mz-btn mz-btn-s ' + (folder === 'outbox' ? 'mz-btn-primary' : '')} onClick={() => setFolder('outbox')}>我提交的</button>
          <button className="mz-btn mz-btn-s" onClick={() => loadReports()}>刷新</button>
        </div>
      </div>

      <ManagementReviews key={user.id} token={token} user={user} />
      {hasPermission(user, 'management.report.write') && <form className="mz-card" style={{ padding: 14, marginBottom: 14 }} onSubmit={submit}>
        <div className="ab" style={{ flexWrap: 'wrap', marginBottom: 10 }}>
          <select value={type} onChange={e => setType(e.target.value)}>
            <option value="weekly">周报</option><option value="monthly">月报</option>
            <option value="ad_hoc">临时汇报</option><option value="notice">通告</option>
          </select>
          <select value={priority} onChange={e => setPriority(e.target.value)}>
            {Object.entries(PRIORITY_LABEL).map(([key, label]) => <option key={key} value={key}>{label}优先级</option>)}
          </select>
          <input placeholder="仓库 / 区域 / 部门" value={scope} onChange={e => setScope(e.target.value)} />
          {['weekly', 'monthly'].includes(type) && <>
            <label>周期开始 <input type="date" value={periodStart} onChange={e => setPeriodStart(e.target.value)} required /></label>
            <label>周期结束 <input type="date" value={periodEnd} onChange={e => setPeriodEnd(e.target.value)} required /></label>
          </>}
        </div>
        <input style={{ width: '100%', marginBottom: 8 }} placeholder="标题" value={title} onChange={e => setTitle(e.target.value)} minLength={2} maxLength={180} required />
        <textarea style={{ width: '100%', minHeight: 100 }} placeholder="工作总结、运营数据、风险与需要协调的事项" value={content} onChange={e => setContent(e.target.value)} minLength={5} maxLength={20000} required />
        <div className="ab" style={{ margin: '10px 0', flexWrap: 'wrap' }}>
          {recipients.map(row => <label key={row.id} style={{ display: 'inline-flex', gap: 6, alignItems: 'center', marginRight: 12, fontSize: 12 }}>
            <input type="checkbox" checked={selected.includes(row.id)} onChange={() => toggleRecipient(row.id)} />
            {row.display_name} · {row.kind === 'leadership' ? '董事会/管理层' : row.kind === 'supervisor' ? '上级' : row.role}
          </label>)}
          {!recipients.length && <span className="tm">当前组织范围没有可用收件人，请先配置上级岗位或联系管理员。</span>}
        </div>
        <button className="mz-btn mz-btn-primary mz-btn-s" disabled={saving || !recipients.length}>{saving ? '提交中…' : '提交汇报'}</button>
      </form>}

      {loading ? <Loading /> : (
        <div style={{ display: 'grid', gap: 10 }}>
          {reports.map(row => <article key={row.id} className="mz-card" style={{ padding: 14 }}>
            <div className="ab" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
              <div><strong>{row.title}</strong><span className="mz-badge" style={{ marginLeft: 8 }}>{TYPE_LABEL[row.report_type] || row.report_type}</span></div>
              <span className="tm">{row.created_at?.slice(0, 16).replace('T', ' ')} · {row.author_name}</span>
            </div>
            <div className="tm" style={{ margin: '6px 0' }}>
              {row.scope_label || '未标注范围'}{row.period_start ? ' · ' + row.period_start + ' 至 ' + row.period_end : ''}
              {row.priority !== 'normal' ? ' · ' + PRIORITY_LABEL[row.priority] : ''}
              {folder === 'inbox' ? ' · ' + (STATUS_LABEL[row.status] || row.status) : ''}
            </div>
            <p style={{ whiteSpace: 'pre-wrap', margin: '8px 0' }}>{row.content}</p>
            {folder === 'outbox' && <div className="tm">收件情况：{(row.recipients || []).map(item => item.display_name + '（' + (STATUS_LABEL[item.status] || item.status) + '）').join('、')}</div>}
            {folder === 'inbox' && row.status === 'unread' && <button className="mz-btn mz-btn-s" onClick={() => mark(row, 'read')}>标记已读</button>}
            {folder === 'inbox' && !['acknowledged', 'resolved'].includes(row.status) && <button className="mz-btn mz-btn-s mz-btn-primary" style={{ marginLeft: 6 }} onClick={() => mark(row, 'acknowledged')}>确认收到</button>}
          </article>)}
          {!reports.length && <div className="mz-card" style={{ padding: 18, color: 'var(--tx3)' }}>暂无记录。</div>}
        </div>
      )}
    </div>
  );
}
