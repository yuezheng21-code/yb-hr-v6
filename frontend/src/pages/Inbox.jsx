import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';

const A = '/api/v1/inbox';
const SEV_LABEL = { bad: '紧急', warn: '待处理', ok: '等对方' };
const URGENT_SEV = { issues: 'bad', compliance: 'bad', mail: 'bad', assets: 'bad' };   // a red item in these groups makes the step a 断点

// the flow steps on top: which groups feed each step, and where to click
const STEPS = [
  ['流转待我处理', ['flows_mine', 'flows_requested'], '/admin-flows', '到「部门流转 / 行政协调」打开那一条，点「处理」：通过 / 退回 / 驳回，或指定下一步处理人；被退回的看原因后重新发起。'],
  ['工单', ['tickets_handle', 'tickets_mine'], '/tickets', 'IT 在「全部」里接单、交验证；提出人在「我的工单」里补充或点「确认完成」。'],
  ['现场问题', ['issues'], '/issue-monitor', '到「问题监控」认领、指派或处理完；是系统的毛病就点「转工单」交给 IT。'],
  ['合规到期', ['compliance'], '/compliance-hub', '到「外部顾问与合规 › 必须项」点「完成」并上传凭证；不会做点「向行政提问」。'],
  // only when the server sends the group (行政 keeps the asset register, so only they see it); a step without its group is left out below
  ['到期资产', ['assets'], '/admin-flows?tab=assets', '到「行政 › 车辆 / 油卡 / 网络」打开那项资产：TÜV / HU 做完、保险或合同续好后，把「下次续约 / 检查」日期改成新的日期，它就不再出现在这里；已经不用的改成「已结束」并填结束日期。'],
  ['邮件 / 信函', ['mail'], '/mail?tab=outbox', '「已发送」里失败的重发；「信函 / 挂号信」里登记送达并上传回执。'],
  ['消息', ['messages'], '/messages', '到「消息」看未读的，看完自动标为已读。'],
];

const when = at => {
  if (!at) return '';
  if (at.length === 10) {   // a due date
    const d = Math.round((new Date(at) - new Date(new Date().toDateString())) / 86400000);
    return d < 0 ? `逾期 ${-d} 天` : d === 0 ? '今天到期' : `还有 ${d} 天`;
  }
  const m = Math.max(0, Math.round((Date.now() - new Date(at).getTime()) / 60000));
  if (m < 60) return `${m} 分钟前`;
  if (m < 60 * 24) return `${Math.floor(m / 60)} 小时前`;
  return `${Math.floor(m / 1440)} 天前`;
};

/** 待办中心 — everything that waits for me, from every channel, in one list; each row jumps to the page where it is handled. */
export default function Inbox({ token }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [at, setAt] = useState(null);
  const load = useCallback(() => api(A, { token }).then(d => { setData(d); setAt(new Date()); }).catch(e => toast(e.message, 'err')), [token]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, [load]);
  if (!data) return <Loading />;
  const byKey = Object.fromEntries(data.groups.map(g => [g.key, g]));
  const steps = STEPS.map(([label, keys, href, help]) => {
    const groups = keys.map(k => byKey[k]).filter(Boolean);
    if (!groups.length) return null;
    const n = groups.reduce((s, g) => s + g.count, 0);
    const urgent = groups.some(g => URGENT_SEV[g.key] && g.items.some(i => i.sev === URGENT_SEV[g.key]))
      || groups.some(g => g.key === 'tickets_handle' && g.items.some(i => i.sev === 'bad'));
    return { label, sub: n ? `${n} 条` : '没有', n, state: n ? (urgent ? 'bad' : 'cur') : 'done', help, onClick: () => navigate(href) };
  }).filter(Boolean);
  const facts = Object.fromEntries(data.groups.map(g => [g.label, g.count]));
  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">待办中心</div>
          <div className="mz-sub">今天等你动手的事，所有通道放在一起：流转、工单、现场问题、合规到期、邮件 / 信函、消息。点一行就跳到处理的地方；这里不存数据，每 60 秒自动刷新。</div></div>
        <div className="cb-actions"><span className="mz-muted">{at ? `更新于 ${at.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })}` : ''}</span><button className="mz-btn mz-btn-s" onClick={load}>刷新</button></div>
      </div>
      <ProcessGuide title="今天的待办" page="待办中心" path="/inbox" token={token} steps={steps} jamAt={10} facts={facts}
        note={data.total ? `共 ${data.total} 条` : '都处理完了 ✓'} />
      {!data.total && <div className="mz-card"><div className="mz-empty">都处理完了 ✓ 现在没有等你处理的事。有新的会出现在这里，侧栏「待办中心」旁边会显示数字。</div></div>}
      {!!data.total && (
        <div style={{ display: 'grid', gap: 14 }}>
          {data.groups.map(g => (
            <div className="mz-card" key={g.key}>
              <div className="mz-card-h">
                <div className="mz-card-t">{g.label} <span className={`mj-tag ${g.count ? (g.items.some(i => i.sev === 'bad') ? 'bad' : 'warn') : 'ok'}`}>{g.count}</span></div>
                <button className="mz-btn mz-btn-s" onClick={() => navigate(g.href)}>全部查看</button>
              </div>
              <div className="mz-muted" style={{ marginBottom: 8 }}>{g.hint}</div>
              {g.items.length ? (
                <div className="mz-scroll"><table className="ws-t" style={{ width: '100%' }}>
                  <thead><tr><th style={{ width: 70 }}>状态</th><th>事项</th><th style={{ width: 110 }}>时间</th><th style={{ width: 80 }} /></tr></thead>
                  <tbody>{g.items.map(it => (
                    <tr key={`${it.kind}-${it.id}`} style={{ cursor: 'pointer' }} onClick={() => navigate(it.href)}>
                      <td><span className={`mj-tag ${it.sev}`}>{SEV_LABEL[it.sev] || it.sev}</span></td>
                      <td style={{ whiteSpace: 'normal' }}><div style={{ fontWeight: 500 }}>{it.title}</div><div className="mz-muted">{it.sub}</div></td>
                      <td className="mz-muted">{when(it.at)}</td>
                      <td><button className="mz-btn mz-btn-s" onClick={e => { e.stopPropagation(); navigate(it.href); }}>去处理</button></td>
                    </tr>
                  ))}</tbody>
                </table></div>
              ) : g.count ? (
                <div className="cb-actions"><span>{g.count} 条未读</span><button className="mz-btn mz-btn-s mz-btn-p" onClick={() => navigate(g.href)}>去看</button></div>
              ) : <div className="mz-empty" style={{ padding: '12px 0' }}>都处理完了 ✓</div>}
              {g.count > g.items.length && g.items.length > 0 && <div className="mz-muted" style={{ marginTop: 6 }}>只列出最新 {g.items.length} 条，共 {g.count} 条——点「全部查看」。</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
