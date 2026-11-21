import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import PositionSelect, { usePositions } from '../components/PositionSelect.jsx';
import { LANG_OPTIONS } from '../i18n/index.js';
import ProcessGuide from '../components/ProcessGuide.jsx';
import { openFile } from './PersonnelFile.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';

const STATUS_COLORS = {
  available: '#10b981', contacted: '#3b82f6', interviewing: '#f59e0b',
  hired: '#8b5cf6', rejected: '#f0526c',
};
const STATUS_LABELS = {
  available: '可用', contacted: '已联系', interviewing: '面试中',
  matched: '已匹配需求', hired: '已录用', rejected: '已拒绝',
};
const SOURCE_TYPE_LABELS = { own: '自有员工', supplier: '供应商人员' };
const CHANNEL_LABELS = { website: '官网', job_board: '招聘网站', employee_referral: '员工推荐', agency: '介绍供应商', social: '社交媒体', direct: '主动联系', manual: '手工录入', other: '其他' };
const BIZ_LABELS = { '9A': '出库', '9B': '入库', '9C': 'WLE', '9D': '卸柜' };

const fmtE = v => v != null ? `€${Number(v).toFixed(2)}` : '-';

export default function Talent({ token, user }) {
  const [talents, setTalents] = useState([]);
  const [pool, setPool] = useState([]);  // 全部人才（不受筛选 / 搜索和 200 条默认上限影响），供流程块看数据许可
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(true);
  const lt = useListTools(talents, { date: 'created_at', supplier: 'supplier_id' }, token);
  const COLS = [
    { label: '姓名', value: 'name' }, { label: '电话', value: 'phone' }, { label: '邮箱', value: 'email' }, { label: '国籍', value: 'nationality' },
    { label: '意向岗位', value: 'position' }, { label: '语言', value: 'languages' }, { label: '技能', value: 'skills' },
    { label: '期望时薪', value: 'expected_rate', type: 'money' }, { label: '状态', value: r => STATUS_LABELS[r.pool_status] || r.pool_status },
    { label: '渠道', value: r => (r.source === 'website' ? '官网投递' : r.source || '手动') },
    { label: '供应商', value: r => lt.supName(r.supplier_id) }, { label: '推荐人', value: 'referrer' }, { label: '登记日期', value: 'created_at', type: 'date' },
  ];
  const [selId, setSelId] = useState(null);
  const [addModal, setAddModal] = useState(false);
  const [matchModal, setMatchModal] = useState(false);
  const [filterStatus, setFilterStatus] = useState('');
  const [filterBizLine, setFilterBizLine] = useState('');
  const [searchQ, setSearchQ] = useState('');
  const [demands, setDemands] = useState([]);
  const [matchDemandId, setMatchDemandId] = useState('');
  const [sourceEvents, setSourceEvents] = useState([]);
  const [eventForm, setEventForm] = useState({ action: 'contacted', occurred_on: new Date().toISOString().slice(0, 10), next_action_on: '' });
  const showToast = useToast();

  const canEdit = ['admin', 'hr', 'mgr'].includes(user?.role);

  const emptyForm = {
    name: '', phone: '', email: '', nationality: '', source_type: 'own',
    source: 'manual', source_detail: '', consent_status: 'not_recorded',
    consent_recorded_on: '', consent_expires_on: '', availability_date: '', preferred_shift: '',
    preferred_biz_line: '', position: '', expected_rate: '',
    languages: '', skills: '', referrer: '', notes: '',
  };
  const [form, setForm] = useState(emptyForm);

  const load = () => {
    setLoading(true);
    const params = new URLSearchParams();
    if (filterStatus) params.set('pool_status', filterStatus);
    if (filterBizLine) params.set('biz_line', filterBizLine);
    if (searchQ) params.set('q', searchQ);
    Promise.all([
      api(`/api/v1/talent?${params}`, { token }),
      api('/api/v1/talent/stats', { token }).catch(() => null),
      api('/api/v1/talent?limit=5000', { token }).catch(() => null),
    ]).then(([t, s, p]) => {
      setTalents(t);
      setStats(s);
      setPool(p || t);  // if the full list cannot be read, fall back to the loaded list rather than showing 0
    }).finally(() => setLoading(false));
  };

  useEffect(() => { load(); }, [filterStatus, filterBizLine, searchQ]); // eslint-disable-line react-hooks/exhaustive-deps

  const selT = talents.find(t => t.id === selId);

  useEffect(() => {
    if (!selId) { setSourceEvents([]); return; }
    api(`/api/v1/hr/candidates/${selId}/source-events`, { token })
      .then(setSourceEvents).catch(() => setSourceEvents([]));
  }, [selId, token]);

  const createTalent = async () => {
    if (!form.name) { showToast('请填写姓名', 'err'); return; }
    try {
      const body = { ...form };
      if (body.expected_rate) body.expected_rate = parseFloat(body.expected_rate);
      else delete body.expected_rate;
      ['consent_recorded_on', 'consent_expires_on', 'availability_date'].forEach(k => { if (!body[k]) delete body[k]; });
      await api('/api/v1/talent', { method: 'POST', body, token });
      showToast('人才已添加'); setAddModal(false); setForm(emptyForm); load();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const navigate = useNavigate();
  // 转为员工: the start date and the position from the 职位表 (decision A; the candidate's wished one is the default
  // when it is a listed position)
  const [hire, setHire] = useState(null);
  const positions = usePositions(token);
  // Warehouse, department and the first login are asked for here, as in 花名册 › 新增员工 (patrol 2026-11-20): without a
  // warehouse the site manager did not see the new person and could not hand in for them, and without a password the
  // account had one that nobody knew.
  const [sites, setSites] = useState([]), [departments, setDepartments] = useState([]);
  useEffect(() => {
    api('/api/v1/warehouses?limit=1000', { token }).then(rows => setSites((rows || []).filter(w => w.site_type !== 'office' && w.status !== 'inactive'))).catch(() => {});
    api('/api/v1/org/meta', { token }).then(m => setDepartments(m.department_tree || [])).catch(() => {});
  }, [token]);
  const hireToEmployee = (tl) => setHire({ talent: tl, join_date: new Date().toISOString().slice(0, 10),
    position: positions.some(p => p.name === tl.position) ? tl.position : '', primary_warehouse: '', department: '', account_username: '', account_password: '', account_lang: 'zh' });
  const hireTier = positions.find(p => p.name === hire?.position)?.tier;
  const hireNoSite = ['office', 'region'].includes(hireTier);       // an office or region position has no warehouse
  const confirmHire = async () => {
    try {
      const r = await api(`/api/v1/personnel/talent/${hire.talent.id}/hire`, { method: 'POST', token, body: {
        join_date: hire.join_date, position: hire.position || null, department: hire.department || null,
        primary_warehouse: hireNoSite ? null : (hire.primary_warehouse || null),
        account_username: hire.account_username || null, account_password: hire.account_password, account_lang: hire.account_lang } });
      showToast(`已创建员工 ${r.emp_no}，请在档案中签订合同`);
      setHire(null);
      navigate(`/employees/${r.employee_id}`);
    } catch (e) { showToast(e.message, 'err'); }
  };
  const updateStatus = async (id, pool_status) => {
    try {
      await api(`/api/v1/talent/${id}`, { method: 'PUT', body: { pool_status }, token });
      showToast('状态已更新'); load();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const matchToDemand = async () => {
    if (!selId || !matchDemandId) { showToast('请先选择一个招聘需求', 'err'); return; }
    try {
      const result = await api(`/api/v1/talent/${selId}/match`, {
        method: 'POST',
        body: { demand_id: parseInt(matchDemandId) },
        token,
      });
      showToast(`匹配建议已保存 · ${result.match_score}分；候选人尚未录用`);
      setMatchModal(false); load();
    } catch (e) { showToast(e.message, 'err'); }
  };

  const recordSourceEvent = async () => {
    if (!selT || !eventForm.occurred_on) return;
    try {
      await api(`/api/v1/hr/candidates/${selT.id}/source-events`, {
        method: 'POST',
        token,
        body: {
          channel: selT.source || 'manual',
          source_detail: selT.source_detail || null,
          action: eventForm.action,
          occurred_on: eventForm.occurred_on,
          next_action_on: eventForm.next_action_on || null,
          consent_status: selT.consent_status || 'not_recorded',
          consent_recorded_on: selT.consent_recorded_on || null,
          consent_expires_on: selT.consent_expires_on || null,
        },
      });
      setEventForm({ ...eventForm, next_action_on: '' });
      const rows = await api(`/api/v1/hr/candidates/${selT.id}/source-events`, { token });
      setSourceEvents(rows);
      showToast('招聘跟进已记录', 'ok');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const openMatchModal = () => {
    api('/api/v1/dispatch?status=open', { token }).then(setDemands).catch(() => {});
    api('/api/v1/dispatch?status=recruiting', { token })
      .then(more => setDemands(prev => [...prev, ...more])).catch(() => {});
    setMatchModal(true);
  };

  const funnelSteps = ['available', 'contacted', 'interviewing', 'matched', 'hired'];

  // 流程块：状态人数来自 /talent/stats（不受筛选影响）；数据许可从全部人才（pool，不受筛选影响）看
  const today = new Date().toISOString().slice(0, 10);
  const bs = stats?.by_status || {};
  const c = st => bs[st] || 0;
  const active = pool.filter(t => !['hired', 'rejected'].includes(t.pool_status));
  const consentOk = t => t.consent_status === 'granted' && !(t.consent_expires_on && t.consent_expires_on < today);
  const noConsent = active.filter(t => !consentOk(t));
  const consentLost = active.filter(t => ['withdrawn', 'expired'].includes(t.consent_status) || (t.consent_status === 'granted' && t.consent_expires_on && t.consent_expires_on < today));
  const inPipe = c('available') + c('contacted') + c('interviewing');
  const steps = [
    { label: '入池', sub: stats?.total ? `共 ${stats.total} 人` : '池子还是空的', state: stats?.total ? 'done' : 'cur', onClick: canEdit ? () => setAddModal(true) : undefined,
      help: '点「+ 添加人才」填姓名、电话、用工来源（自有 / 供应商）、招聘渠道、意向业务线和可到岗日期；官网投递的自动进池并带简历（选中后点「查看简历」）。' },
    { label: '同意 / 资料齐', sub: noConsent.length ? `${noConsent.length} 人没有数据许可` : '资料齐', n: noConsent.length, state: consentLost.length ? 'bad' : noConsent.length ? 'cur' : 'done',
      help: '选中人看「隐私记录」：必须是「已记录许可」（添加时在「数据使用记录」选，并填记录日期和复核日期）。没有许可、已撤回或已到期的不能匹配需求，撤回的要删除资料。电话、可到岗日期、意向班次、期望时薪填齐。' },
    { label: '可用', sub: inPipe ? `可用 ${c('available')} · 已联系 ${c('contacted')} · 面试 ${c('interviewing')}` : '没有可用的人', n: inPipe, state: inPipe ? 'cur' : 'done',
      onClick: () => setFilterStatus(c('available') ? 'available' : c('contacted') ? 'contacted' : 'interviewing'),
      help: '选中人依次点「联系」→「→ 面试」→「录用 & 匹配」挑一条用工需求；每次联系在「来源与招聘跟进」点「记录」并填下次跟进日期。不合适点「拒绝」。' },
    { label: '已派', sub: c('matched') + c('hired') ? `已匹配 ${c('matched')} · 已录用 ${c('hired')}` : '', state: c('matched') + c('hired') ? 'done' : 'todo', onClick: () => setFilterStatus(c('matched') ? 'matched' : 'hired'),
      help: '匹配后到「用工需求」看填满进度；试工通过点「转为员工 · 建档」，系统建人事档案并改为「已录用」，接着在档案里签合同。' },
  ];

  return (
    <div>
      {(stats || !loading) && (
        <ProcessGuide title="人才储备池的流程" page="人才储备池" path="/talent" token={token} steps={steps} jamAt={8}
          facts={{ 入池总数: stats?.total || 0, 可用: c('available'), 已匹配需求: c('matched'), 已录用: c('hired'), 没有数据许可: noConsent.length }}
          warnings={consentLost.map(t => `${t.name} 数据许可${t.consent_status === 'withdrawn' ? '已撤回' : '已到期'}，不能再匹配`).slice(0, 8)} />
      )}
      {/* Stats + funnel */}
      {stats && (
        <div style={{ marginBottom: 16 }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <div style={{ display: 'flex', gap: 4 }}>
              {funnelSteps.map((s, i) => (
                <div key={s} style={{ display: 'flex', alignItems: 'center' }}>
                  <div style={{
                    background: STATUS_COLORS[s] + '20', border: `1px solid ${STATUS_COLORS[s]}`,
                    borderRadius: 'var(--R2)', padding: '8px 14px', textAlign: 'center', minWidth: 70,
                  }}>
                    <div style={{ fontSize: 9, color: STATUS_COLORS[s] }}>{STATUS_LABELS[s]}</div>
                    <div style={{ fontWeight: 700, fontSize: 18, color: STATUS_COLORS[s] }}>
                      {stats.by_status?.[s] || 0}
                    </div>
                  </div>
                  {i < funnelSteps.length - 1 && (
                    <span style={{ color: 'var(--tx3)', margin: '0 4px', fontSize: 14 }}>›</span>
                  )}
                </div>
              ))}
            </div>
            {canEdit && (
              <button className="b bga" style={{ marginLeft: 'auto' }}
                onClick={() => setAddModal(true)}>
                + 添加人才
              </button>
            )}
          </div>
        </div>
      )}

      {/* Search + Filters */}
      <div style={{ display: 'flex', gap: 8, marginBottom: 12, flexWrap: 'wrap', alignItems: 'center' }}>
        <input className="inp" placeholder="搜索姓名..." style={{ width: 140 }}
          value={searchQ} onChange={e => setSearchQ(e.target.value)} />
        <select className="inp" style={{ width: 110 }} value={filterStatus} onChange={e => setFilterStatus(e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(STATUS_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select className="inp" style={{ width: 110 }} value={filterBizLine} onChange={e => setFilterBizLine(e.target.value)}>
          <option value="">全部业务线</option>
          {Object.entries(BIZ_LABELS).map(([k, v]) => <option key={k} value={k}>{k} {v}</option>)}
        </select>
        {!stats && canEdit && (
          <button className="b bga" style={{ marginLeft: 'auto' }} onClick={() => setAddModal(true)}>
            + 添加人才
          </button>
        )}
      </div>

      <ListToolbar lt={lt} title="人才储备池" columns={COLS} token={token} dateLabel="登记日期" />
      <div style={{ display: 'flex', gap: 12, height: 'calc(100vh - 340px)', overflow: 'hidden' }}>
        {/* List */}
        <div style={{ width: 280, flexShrink: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 6 }}>
          {loading ? <Loading /> : lt.rows.map(t => (
            <div key={t.id} onClick={() => setSelId(t.id)}
              style={{
                padding: '10px 12px', borderRadius: 'var(--R2)', cursor: 'pointer',
                border: `1px solid ${selId === t.id ? 'var(--ac)' : 'var(--bd)'}`,
                background: selId === t.id ? 'color-mix(in srgb, var(--ac) 7%, transparent)' : 'var(--bg2)',
              }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                <span style={{ fontWeight: 700, fontSize: 13 }}>{t.name}{t.source === 'website' && <span style={{ marginLeft: 6, fontSize: 9, fontWeight: 500, color: 'var(--ac2)' }}>官网投递</span>}</span>
                <span style={{
                  fontSize: 9, padding: '2px 6px', borderRadius: 4,
                  background: (STATUS_COLORS[t.pool_status] || '#94a3b8') + '25',
                  color: STATUS_COLORS[t.pool_status] || '#94a3b8',
                }}>{STATUS_LABELS[t.pool_status] || t.pool_status}</span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--tx2)', marginBottom: 2 }}>
                {t.position || '-'} · {BIZ_LABELS[t.preferred_biz_line] || t.preferred_biz_line || '-'}
              </div>
              <div style={{ fontSize: 10, color: 'var(--tx3)' }}>
                {SOURCE_TYPE_LABELS[t.source_type] || t.source_type} · {CHANNEL_LABELS[t.source] || t.source || '手工录入'} · {t.nationality || '-'}
                {t.expected_rate && ` · ${fmtE(t.expected_rate)}/h`}
              </div>
            </div>
          ))}
          {!loading && talents.length === 0 && (
            <div style={{ textAlign: 'center', padding: 20, color: 'var(--tx3)', fontSize: 11 }}>暂无人才记录</div>
          )}
        </div>

        {/* Detail */}
        {selT ? (
          <div style={{ flex: 1, overflowY: 'auto' }}>
            <div className="cd">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 14 }}>
                <div>
                  <span style={{ fontWeight: 700, fontSize: 20 }}>{selT.name}</span>
                  <span style={{
                    marginLeft: 10, fontSize: 10, padding: '3px 8px', borderRadius: 4,
                    background: (STATUS_COLORS[selT.pool_status] || '#94a3b8') + '25',
                    color: STATUS_COLORS[selT.pool_status] || '#94a3b8',
                  }}>{STATUS_LABELS[selT.pool_status] || selT.pool_status}</span>
                </div>
                {canEdit && (
                  <div style={{ display: 'flex', gap: 6 }}>
                    {selT.pool_status === 'available' && (
                      <button className="b bgs" onClick={() => updateStatus(selT.id, 'contacted')}>联系</button>
                    )}
                    {selT.pool_status === 'contacted' && (
                      <button className="b bgs" onClick={() => updateStatus(selT.id, 'interviewing')}>→ 面试</button>
                    )}
                    {selT.pool_status === 'interviewing' && (
                      <button className="b bga" onClick={() => openMatchModal()}>录用 & 匹配</button>
                    )}
                    {['admin', 'hr'].includes(user?.role) && ['interviewing', 'hired'].includes(selT.pool_status) && !(selT.notes || '').includes('→ 员工') && (
                      <button className="b bga" onClick={() => hireToEmployee(selT)}>转为员工 · 建档</button>
                    )}
                    {selT.pool_status !== 'rejected' && selT.pool_status !== 'hired' && (
                      <button className="b" style={{ background: '#ef444420', color: '#ef4444', border: '1px solid #ef4444' }}
                        onClick={() => updateStatus(selT.id, 'rejected')}>拒绝</button>
                    )}
                  </div>
                )}
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                {[
                  ['姓名', selT.name],
                  ['电话', selT.phone || '-'],
                  ['邮箱', selT.email || '-'],
                  ['国籍', selT.nationality || '-'],
                  ['用工来源', SOURCE_TYPE_LABELS[selT.source_type] || selT.source_type],
                  ['招聘渠道', `${CHANNEL_LABELS[selT.source] || selT.source || '手工录入'}${selT.source_detail ? ` · ${selT.source_detail}` : ''}`],
                  ['隐私记录', selT.consent_status || '未记录'],
                  ['可到岗日期', selT.availability_date || '-'],
                  ['意向班次', selT.preferred_shift || '-'],
                  ['意向业务线', BIZ_LABELS[selT.preferred_biz_line] || selT.preferred_biz_line || '-'],
                  ['意向岗位', selT.position || '-'],
                  ['期望时薪', selT.expected_rate ? `${fmtE(selT.expected_rate)}/h` : '-'],
                  ['语言', selT.languages || '-'],
                  ['技能', selT.skills || '-'],
                  ['推荐人', selT.referrer || '-'],
                  
                  ['匹配评分', selT.match_score != null ? `${selT.match_score}分` : '-'],
                  ['创建人', selT.created_by || '-'],
                  ['创建时间', selT.created_at?.slice(0, 10) || '-'],
                ].map(([label, val]) => (
                  <div key={label}>
                    <div style={{ fontSize: 10, color: 'var(--tx3)' }}>{label}</div>
                    <div style={{ fontWeight: 600, fontSize: 13 }}>{val}</div>
                  </div>
                ))}
                {selT.cv_file_id && (
                  <div style={{ gridColumn: '1/-1' }}>
                    <button className="b bgh" onClick={() => openFile(`/api/v1/leads/talent/${selT.id}/cv`, token).catch(e => showToast(e.message, 'err'))}>查看简历</button>
                  </div>
                )}
                {selT.notes && (
                  <div style={{ gridColumn: '1/-1' }}>
                    <div style={{ fontSize: 10, color: 'var(--tx3)' }}>备注</div>
                    <div style={{ fontSize: 12, color: 'var(--tx2)', whiteSpace: 'pre-wrap' }}>{selT.notes}</div>
                  </div>
                )}
                <div style={{ gridColumn: '1/-1', borderTop: '1px solid var(--bd)', paddingTop: 10, marginTop: 4 }}>
                  <div style={{ fontWeight: 700, fontSize: 12, marginBottom: 8 }}>来源与招聘跟进</div>
                  {sourceEvents.slice(0, 5).map(ev => (
                    <div key={ev.id} style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 11, color: 'var(--tx2)', padding: '3px 0' }}>
                      <span>{ev.occurred_on} · {ev.action} · {CHANNEL_LABELS[ev.channel] || ev.channel}</span>
                      <span>{ev.next_action_on ? `下次：${ev.next_action_on}` : ev.consent_status}</span>
                    </div>
                  ))}
                  {canEdit && <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
                    <select className="inp" style={{ flex: 1, minWidth: 120 }} value={eventForm.action} onChange={e => setEventForm({ ...eventForm, action: e.target.value })}>
                      <option value="contacted">已联系</option><option value="interview">面试</option><option value="availability_confirmed">确认可到岗</option><option value="offer">发出录用意向</option><option value="follow_up">后续跟进</option>
                    </select>
                    <input className="inp" style={{ width: 135 }} type="date" value={eventForm.occurred_on} onChange={e => setEventForm({ ...eventForm, occurred_on: e.target.value })} />
                    <input className="inp" style={{ width: 135 }} type="date" title="下次跟进日期" value={eventForm.next_action_on} onChange={e => setEventForm({ ...eventForm, next_action_on: e.target.value })} />
                    <button className="b bgs" onClick={recordSourceEvent}>记录</button>
                  </div>}
                </div>
              </div>
            </div>
          </div>
        ) : (
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--tx3)', fontSize: 13 }}>
            ← 选择左侧人才查看详情
          </div>
        )}
      </div>

      {/* Add modal */}
      {hire && (
        <Modal title={`转为员工 · ${hire.talent.name}`} onClose={() => setHire(null)}>
          <div className="mz-field"><label>入职日期</label>
            <input className="mz-input" type="date" required value={hire.join_date} onChange={e => setHire({ ...hire, join_date: e.target.value })} /></div>
          <div className="mz-field"><label>职位（职位表）</label>
            <PositionSelect token={token} value={hire.position} onChange={v => setHire({ ...hire, position: v })} />
            {hire.talent.position && !positions.some(p => p.name === hire.talent.position) && <span className="mz-hint">意向岗位「{hire.talent.position}」不在职位表里，请选一个职位。</span>}</div>
          {!hireNoSite && <div className="mz-field"><label>仓库</label>
            <select className="mz-select" value={hire.primary_warehouse} onChange={e => setHire({ ...hire, primary_warehouse: e.target.value })}>
              <option value="">— 还没定 —</option>{sites.map(w => <option key={w.code} value={w.code}>{w.code} · {w.name}</option>)}</select>
            {!hire.primary_warehouse && <span className="mz-hint">不选仓库，驻仓经理看不到这个人，也不能替他代交入职材料；以后可以在花名册里补。</span>}</div>}
          <div className="mz-field"><label>部门</label>
            <select className="mz-select" value={hire.department} onChange={e => setHire({ ...hire, department: e.target.value })}>
              <option value="">未分配</option>{departments.map(d => <option key={d.id} value={d.name}>{'\u3000'.repeat(d.depth || 0)}{d.name}</option>)}</select></div>
          <div className="mz-field"><label>初始登录密码 *</label>
            <input className="mz-input" type="password" autoComplete="new-password" minLength={8} maxLength={72} placeholder="至少 8 位" value={hire.account_password}
              onChange={e => setHire({ ...hire, account_password: e.target.value })} />
            <span className="mz-hint">请把这个密码交给本人，本人登录后可以自己改。系统只保存密码哈希，之后不再显示。</span></div>
          <div className="mz-field"><label>本人看的语言</label>
            <select className="mz-select" value={hire.account_lang} onChange={e => setHire({ ...hire, account_lang: e.target.value })}>
              {LANG_OPTIONS.map(([code, label]) => <option key={code} value={code}>{label}</option>)}</select>
            <span className="mz-hint">手机界面和系统发给本人的消息（入职材料、临时班……）都用这种语言；本人以后在手机上改语言，这里也跟着改。</span></div>
          <div className="mz-field"><label>登录用户名（可不填）</label>
            <input className="mz-input" value={hire.account_username} placeholder="不填就用姓名拼写（如 annamueller）" maxLength={30} autoCapitalize="none" autoCorrect="off" spellCheck={false}
              onChange={e => setHire({ ...hire, account_username: e.target.value.trim().toLowerCase() })} /></div>
          <div className="mz-actions" style={{ justifyContent: 'flex-end' }}>
            <button className="mz-btn" onClick={() => setHire(null)}>取消</button>
            <button className="mz-btn mz-btn-p" disabled={!hire.join_date || !hire.position || (hire.account_password || '').length < 8} onClick={confirmHire}>建立员工档案</button>
          </div>
        </Modal>
      )}
      {addModal && (
        <Modal title="添加人才" onClose={() => setAddModal(false)}>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            {[
              ['name', '姓名 *', 'text'],
              ['phone', '电话', 'text'],
              ['email', '邮箱', 'email'],
              ['nationality', '国籍', 'text'],
              ['position', '意向岗位', 'text'],
              ['expected_rate', '期望时薪(€/h)', 'number'],
              ['languages', '语言能力', 'text'],
              ['skills', '技能特长', 'text'],
              ['referrer', '推荐人', 'text'],
            ].map(([k, label, type]) => (
              <div key={k}>
                <label style={{ fontSize: 11, color: 'var(--tx3)' }}>{label}</label>
                <input className="inp" type={type} value={form[k]}
                  onChange={e => setForm({ ...form, [k]: e.target.value })} />
              </div>
            ))}
            <div>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>用工来源</label>
              <select className="inp" value={form.source_type} onChange={e => setForm({ ...form, source_type: e.target.value })}>
                <option value="own">自有员工</option>
                <option value="supplier">供应商人员</option>
              </select>
            </div>
            <div>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>招聘渠道</label>
              <select className="inp" value={form.source} onChange={e => setForm({ ...form, source: e.target.value })}>
                {Object.entries(CHANNEL_LABELS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </div>
            {[
              ['source_detail', '渠道补充说明', 'text'],
              ['availability_date', '可到岗日期', 'date'],
              ['preferred_shift', '意向班次', 'text'],
            ].map(([k, label, type]) => <div key={k}>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>{label}</label>
              <input className="inp" type={type} value={form[k]} onChange={e => setForm({ ...form, [k]: e.target.value })} />
            </div>)}
            <div>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>数据使用记录</label>
              <select className="inp" value={form.consent_status} onChange={e => setForm({ ...form, consent_status: e.target.value })}>
                <option value="not_recorded">未记录</option><option value="granted">已记录许可</option><option value="withdrawn">已撤回</option>
              </select>
            </div>
            {[
              ['consent_recorded_on', '记录日期'],
              ['consent_expires_on', '复核日期'],
            ].map(([k, label]) => <div key={k}>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>{label}</label>
              <input className="inp" type="date" value={form[k]} onChange={e => setForm({ ...form, [k]: e.target.value })} />
            </div>)}
            <div>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>意向业务线</label>
              <select className="inp" value={form.preferred_biz_line} onChange={e => setForm({ ...form, preferred_biz_line: e.target.value })}>
                <option value="">不限</option>
                {Object.entries(BIZ_LABELS).map(([k, v]) => <option key={k} value={k}>{k} {v}</option>)}
              </select>
            </div>
            <div style={{ gridColumn: '1/-1' }}>
              <label style={{ fontSize: 11, color: 'var(--tx3)' }}>备注</label>
              <textarea className="inp" rows={2} value={form.notes}
                onChange={e => setForm({ ...form, notes: e.target.value })} />
            </div>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 14 }}>
            <button className="b bgs" onClick={() => setAddModal(false)}>取消</button>
            <button className="b bga" onClick={createTalent}>添加</button>
          </div>
        </Modal>
      )}

      {/* Match modal */}
      {matchModal && selT && (
        <Modal title={`推荐给招聘需求 — ${selT.name}`} onClose={() => setMatchModal(false)}>
          <div style={{ marginBottom: 12 }}>
            <label style={{ fontSize: 11, color: 'var(--tx3)' }}>选择招聘需求</label>
            <select className="inp" value={matchDemandId} onChange={e => setMatchDemandId(e.target.value)}>
              <option value="">选择需求</option>
              {demands.map(d => (
                <option key={d.id} value={d.id}>
                  {d.demand_no} — {d.warehouse_code} {d.biz_line} ({d.matched_count}/{d.headcount}人)
                </option>
              ))}
            </select>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button className="b bgs" onClick={() => setMatchModal(false)}>取消</button>
            <button className="b bga" onClick={matchToDemand}>保存匹配建议</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
