import { Fragment, useCallback, useRef, useState } from 'react';
import { usePolling } from '../context/PageTabContext.jsx';
import { useNavigate } from 'react-router-dom';
import { Maximize2 } from 'lucide-react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Fishbone } from '../components/viz/index.jsx';
import UserPicker from '../components/UserPicker.jsx';

// who can be handed a problem: site and operations management, and IT
const OWNER_ROLES = ['admin', 'mgr', 'wh', 'operations_director', 'regional_manager', 'warehouse_manager', 'team_leader'];

// 鱼骨图: every problem type sits on the bone of its cause
const BONES = [
  ['time', '时效', ['job_overdue', 'job_risk', 'job_stalled']],
  ['people', '人员', ['job_unstaffed']],
  ['hours', '工时合规', ['overtime_case', 'long_shift_limit', 'short_rest', 'long_shift', 'relief_due', 'no_break', 'missing_clock_out']],
  ['data', '数据', ['ops_unmatched', 'feed_silent']],
];
const SHORT = { job_overdue: '超时', job_risk: '有超时风险', job_stalled: '停滞', job_unstaffed: '无人开工',
  overtime_case: '超时未下班', long_shift_limit: '到 10 小时上限', short_rest: '休息不足 11 小时', long_shift: '接近上限', relief_due: '安排接班', no_break: '6 小时未休', missing_clock_out: '漏打下班卡', ops_unmatched: '记录未匹配', feed_silent: '数据中断' };

const ago = iso => { const m = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000)); return m < 60 ? `${m} 分钟` : `${Math.floor(m / 60)} 小时 ${m % 60} 分`; };

/** 问题监控: every problem found on the live data, worst first; acknowledge, assign, resolve. */
export default function IssueMonitor({ token }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [rows, setRows] = useState(null);
  const [tab, setTab] = useState('open');
  const [screen, setScreen] = useState(false);
  const [filter, setFilter] = useState({ wh: '', cat: '' });
  const [assign, setAssign] = useState(null); // { id, owners } — the small 指派 popover under one row
  const [weekly, setWeekly] = useState(null);  // 周报: counts per week × warehouse × type, no names
  const box = useRef(null);

  const load = useCallback(() => (tab === 'weekly'
    ? api('/api/v1/work-jobs/issues/weekly?weeks=8', { token }).then(w => { setWeekly(w); setRows([]); })
    : api(`/api/v1/work-jobs/issues?status=${tab}${screen ? '&screen=1' : ''}`, { token }).then(setRows))
    .catch(e => toast(e.message, 'err')), [token, tab, screen]);
  usePolling(load, 15000);

  const act = async (row, action, extra = {}) => {
    const body = { action, ...extra };
    if (action === 'assign') {
      if (!body.owners?.length) return toast('请先选一个人', 'err');
    }
    if (action === 'resolve') {
      // 超时未下班 is a case in the site manager's name: closed with the reason in writing (at least 10 characters)
      const note = window.prompt(row.category === 'overtime_case' ? '为什么没有按时换下来？以后怎么避免？（至少 10 个字）' : '怎么处理的？');
      if (!note) return;
      body.note = note;
    }
    try { await api(`/api/v1/work-jobs/issues/${row.id}`, { method: 'POST', token, body }); setAssign(null); load(); } catch (e) { toast(e.message, 'err'); }
  };
  // a site problem that is really a system fault (data break, unmatched records) goes to IT as a ticket, with the context filled in
  const toTicket = r => {
    const body = [`仓库：${r.warehouse_code || '—'}`, `类型：${r.category_label}`, `发现于：${new Date(r.first_seen).toLocaleString('de-DE')}（已持续 ${ago(r.first_seen)}）`,
      r.detail ? `详情：${r.detail}` : '', r.person ? `涉及：${r.person}` : '', `问题监控编号：#${r.id}`].filter(Boolean).join('\n');
    navigate(`/tickets?new=1&kind=data&title=${encodeURIComponent(r.title)}&body=${encodeURIComponent(body)}`);
  };
  const toggleScreen = () => {
    if (document.fullscreenElement) { document.exitFullscreen(); setScreen(false); } else { box.current?.requestFullscreen?.(); setScreen(true); }
  };

  if (!rows) return <div className="tm">加载中…</div>;
  const cats = [...new Map(rows.map(r => [r.category, r.category_label])).entries()];
  const whs = [...new Set(rows.map(r => r.warehouse_code).filter(Boolean))].sort();
  const boneCats = Object.fromEntries(BONES.map(([k, , cs]) => [k, cs]));
  const catMatch = r => !filter.cat || r.category === filter.cat || (boneCats[filter.cat] || []).includes(r.category);
  const shown = rows.filter(r => (!filter.wh || r.warehouse_code === filter.wh) && catMatch(r));
  const inWh = rows.filter(r => !filter.wh || r.warehouse_code === filter.wh);
  const bones = BONES.map(([key, label, cs]) => ({ key, label, items: cs.map(c => {
    const hit = inWh.filter(r => r.category === c);
    return { key: c, label: SHORT[c] || c, n: hit.length, sev: hit.some(r => r.severity === 'bad') ? 'bad' : 'warn' };
  }) }));
  const open = rows.filter(r => r.status === 'open');
  return (
    <div className={`mz im${screen ? ' im-screen' : ''}`} ref={box}>
      <div className="ab" style={{ justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, flexWrap: 'wrap', gap: 10 }}>
        <div><h2 style={{ margin: 0 }}>问题监控</h2><div className="tm" style={{ marginTop: 6 }}>每 15 秒检查：超时、停滞、无人开工、工时上限、漏打卡、数据中断，原因消失会自动关闭。分三级：「实时」只限阻断性问题（如到每日 10 小时上限），15 分钟没人认领通知驻仓经理、45 分钟升级到区域经理；其余进「收班清单」，两天还没处理才通知驻仓经理；「周报」只看趋势，不含姓名。系统不监控个人是否在作业。</div><div className="tm" style={{ marginTop: 4 }}>到点必须下班：工作满 9 小时通知组长安排接班，9.5 小时提醒工人本人，10 小时报警；过了上限 15 分钟还没下班，记成驻仓经理名下的案件，写明原因才能关闭。</div></div>
        <div className="ab" style={{ gap: 8 }}>
          <button className={`mz-btn mz-btn-s${tab === 'open' ? ' mz-btn-p' : ''}`} onClick={() => setTab('open')}>进行中</button>
          <button className={`mz-btn mz-btn-s${tab === 'closed' ? ' mz-btn-p' : ''}`} onClick={() => setTab('closed')}>今天已关闭</button>
          <button className={`mz-btn mz-btn-s${tab === 'weekly' ? ' mz-btn-p' : ''}`} onClick={() => setTab('weekly')}>周报</button>
          <button className="mz-btn mz-btn-s" onClick={toggleScreen}><Maximize2 size={14} /> 大屏（隐藏姓名）</button>
        </div>
      </div>

      {tab === 'open' && <div className="lb-kpis">
        <div className={rows.some(r => r.severity === 'bad') ? 'bad' : ''}><span>严重</span><b>{rows.filter(r => r.severity === 'bad').length}</b></div>
        <div className={rows.some(r => r.severity === 'warn') ? 'warn' : ''}><span>警告</span><b>{rows.filter(r => r.severity === 'warn').length}</b></div>
        <div className={open.length ? 'warn' : ''}><span>没人认领</span><b>{open.length}</b></div>
        <div className={rows.some(r => r.escalation) ? 'bad' : ''}><span>已升级</span><b>{rows.filter(r => r.escalation).length}</b></div>
        <div><span>处理中</span><b>{rows.filter(r => r.status === 'acked').length}</b></div>
      </div>}

      {tab === 'open' && <section className="vz-card" style={{ marginBottom: 14 }}>
        <h3>鱼骨图 · 问题出在哪</h3>
        <div className="vz-note">鱼头是结果，每根鱼骨是一类原因；点鱼骨或原因只看那一类，再点一次取消。</div>
        <Fishbone effect={`${inWh.length} 个问题`} sub={filter.wh || '全部仓库'} bones={bones} active={filter.cat} onPick={k => setFilter(f => ({ ...f, cat: k || '' }))} />
      </section>}

      {tab === 'weekly' && <section className="vz-card" style={{ marginBottom: 14 }}>
        <h3>周报 · 最近 8 周</h3>
        <div className="vz-note">每周每个仓每类问题出现几次、几次超过一天才处理完。只看趋势，不含姓名。</div>
        {!weekly?.length ? <div className="mz-empty">最近 8 周没有问题记录</div> : <table className="mz-table"><thead><tr><th>周</th><th>仓库</th><th>类型</th><th>级别</th><th>次数</th><th>超过一天</th></tr></thead>
          <tbody>{weekly.map(w => <tr key={`${w.week}-${w.warehouse_code}-${w.category}`}><td>{w.week}</td><td>{w.warehouse_code || '—'}</td><td>{w.category_label}</td>
            <td>{w.tier === 'realtime' ? '实时' : '收班清单'}</td><td>{w.count}</td><td>{w.open_over_a_day}</td></tr>)}</tbody></table>}
      </section>}

      {tab !== 'weekly' && <>
      <div className="im-filters">
        <button className={`sd-person${!filter.cat ? ' on' : ''}`} onClick={() => setFilter(f => ({ ...f, cat: '' }))}>全部类型</button>
        {cats.map(([k, label]) => <button key={k} className={`sd-person${filter.cat === k ? ' on' : ''}`} onClick={() => setFilter(f => ({ ...f, cat: f.cat === k ? '' : k }))}>{label} {rows.filter(r => r.category === k).length}</button>)}
        {whs.length > 1 && <select className="mz-select" value={filter.wh} onChange={e => setFilter(f => ({ ...f, wh: e.target.value }))}><option value="">全部仓库</option>{whs.map(w => <option key={w} value={w}>{w}</option>)}</select>}
      </div>

      {!shown.length && <div className="mz-empty">{tab === 'open' ? '现在没有问题' : '今天还没有关闭的问题'}</div>}
      <div className="im-list">
        {shown.map(r => (<Fragment key={r.id}>
          <div className={`im-row sev-${r.severity} st-${r.status}`}>
            <div className="im-main">
              <div className="im-h"><span className={`mj-tag ${r.severity === 'bad' ? 'bad' : 'warn'}`}>{r.category_label}</span><b>{r.title}</b>
                <span className={`mj-tag${r.tier === 'realtime' ? ' bad' : ''}`}>{r.tier === 'realtime' ? '实时' : '收班清单'}</span>
                {r.escalation > 0 && <span className="mj-tag bad">已升级{r.escalation > 1 ? ' ×2' : ''}</span>}{r.status === 'acked' && <span className="mj-tag ok">处理中</span>}</div>
              <div className="tm">{[r.warehouse_code, r.person, r.detail].filter(Boolean).join(' · ')}</div>
              <div className="tm">{tab === 'open' ? `已持续 ${ago(r.first_seen)}` : `${r.status === 'auto_closed' ? '自动关闭' : '已处理'} · ${r.closed_by || ''}`}{r.owner ? ` · 负责人 ${r.owner}` : ''}{r.acked_by ? ` · ${r.acked_by} 认领` : ''}{r.note ? ` · ${r.note}` : ''}</div>
            </div>
            {tab === 'open' && !screen && <div className="im-actions">
              {r.status === 'open' && <button className="mz-btn mz-btn-s" onClick={() => act(r, 'ack')}>认领</button>}
              <button className={`mz-btn mz-btn-s${assign?.id === r.id ? ' mz-btn-p' : ''}`} onClick={() => setAssign(a => a?.id === r.id ? null : { id: r.id, owners: [] })}>指派</button>
              <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => act(r, 'resolve')}>处理完</button>
              <button className="mz-btn mz-btn-s" title="是系统本身的毛病（数据没进来、工号对不上）？交给 IT，自动带上仓库、类型、发现时间" onClick={() => toTicket(r)}>转工单</button>
            </div>}
          </div>
          {assign?.id === r.id && tab === 'open' && !screen && (
            <div className="mz-card" style={{ display: 'grid', gap: 8, marginTop: -4 }}>
              <div className="tm">交给谁处理？选一个或几个人（最多 5 人）——他们会收到消息「问题交给你处理：{r.title}」</div>
              <UserPicker token={token} value={assign.owners} onChange={owners => setAssign(a => ({ ...a, owners }))} roles={OWNER_ROLES} max={5} placeholder="输入姓名，从管理人员里选" />
              <div className="cb-actions">
                <button className="mz-btn mz-btn-s mz-btn-p" disabled={!assign.owners.length} onClick={() => act(r, 'assign', { owners: assign.owners })}>确定</button>
                <button className="mz-btn mz-btn-s" onClick={() => setAssign(null)}>取消</button>
              </div>
            </div>
          )}
        </Fragment>))}
      </div>
      </>}
    </div>
  );
}
