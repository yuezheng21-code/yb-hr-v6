import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { Modal } from '../components/Modal.jsx';
import { StatusBadge } from '../components/StatusBadge.jsx';
import { useListTools, ListToolbar } from '../components/ListTools.jsx';
import ProcessGuide from '../components/ProcessGuide.jsx';
import MailHistory from '../components/MailHistory.jsx';

const RATINGS = ['A','B','C'];

export default function Suppliers({ token, user }) {
  const navigate = useNavigate();
  const [suppliers, setSuppliers] = useState([]);
  const [loading, setLoading] = useState(true);
  // this month's supplier settlements (结算 › 供应商), for the last two steps of the flow; null when the role cannot read them
  const [settle, setSettle] = useState(null);
  const [search, setSearch] = useState('');
  const [editModal, setEditModal] = useState(null);
  const [form, setForm] = useState({});
  const { t } = useLang();
  const showToast = useToast();
  const COLS = [
    { label: '编号', value: 'code' }, { label: '名称', value: 'name' }, { label: '类型', value: 'supplier_type' }, { label: '业务线', value: 'biz_line' },
    { label: '合同号', value: 'contract_no' }, { label: '合同开始', value: 'contract_start', type: 'date' }, { label: '合同结束', value: 'contract_end', type: 'date' },
    { label: '联系人', value: 'contact_person' }, { label: '电话', value: 'phone' }, { label: '邮箱', value: 'email' },
    { label: '评级', value: 'rating' }, { label: '报税', value: 'tax_handle' }, { label: '状态', value: s => (s.status === 'active' ? '合作中' : '停止合作') },
  ];

  const canEdit = ['admin','hr','mgr'].includes(user?.role);

  const load = () => {
    setLoading(true);
    api('/api/v1/suppliers?limit=1000', { token }).then(setSuppliers).catch(() => setSuppliers([])).finally(() => setLoading(false));
    api(`/api/v1/settlements/supplier?period=${new Date().toISOString().slice(0, 7)}`, { token }).then(setSettle).catch(() => setSettle(null));
  };
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const filtered = suppliers.filter(s =>
    !search || s.name?.toLowerCase().includes(search.toLowerCase()) ||
    s.contact_person?.toLowerCase().includes(search.toLowerCase())
  );
  const lt = useListTools(filtered, { date: 'contract_start' }, token);

  const openNew = () => {
    setForm({ biz_line:'渊博', rating:'B', status:'active', tax_handle:'供应商自行报税' });
    setEditModal('new');
  };
  const openEdit = (s) => { setForm({ ...s }); setEditModal(s.id); };

  const save = async () => {
    try {
      if (editModal === 'new') {
        await api('/api/v1/suppliers', { method:'POST', body:form, token });
      } else {
        await api(`/api/v1/suppliers/${editModal}`, { method:'PUT', body:form, token });
      }
      setEditModal(null); load(); showToast(editModal === 'new' ? '供应商已创建' : '供应商已更新');
    } catch (e) { showToast(e.message, 'err'); }
  };

  const del = async (id) => {
    if (!confirm('确认删除该供应商？')) return;
    try {
      await api(`/api/v1/suppliers/${id}`, { method:'DELETE', token });
      load(); showToast('已删除');
    } catch (e) { showToast(e.message, 'err'); }
  };

  // 流程块：数字来自供应商列表（合同号 / 合同到期）和本月供应商结算单
  const todayStr = new Date().toISOString().slice(0, 10);
  const active = suppliers.filter(s => s.status === 'active');
  const noContract = active.filter(s => !s.contract_no);
  const expired = active.filter(s => s.contract_end && s.contract_end < todayStr);
  const period = new Date().toISOString().slice(0, 7);
  const nSettle = st => (settle || []).filter(r => r.status === st).length;
  const steps = [
    { label: '登记', sub: active.length ? `${active.length} 家合作中` : '还没有供应商', state: active.length ? 'done' : 'cur', onClick: canEdit ? openNew : undefined,
      help: '点右上「+ 新建供应商」：名称、业务线、联系人、电话、邮箱、报税方式（自行报税 / 我方代报税）、评级。不再合作的点「编辑」改成「停止合作」，不要删，结算历史还要用。' },
    { label: '合规资料', sub: noContract.length + expired.length ? `${noContract.length} 家没合同号${expired.length ? ` · ${expired.length} 家合同到期` : ''}` : '合同齐全', n: noContract.length + expired.length, state: expired.length ? 'bad' : noContract.length ? 'cur' : active.length ? 'done' : 'todo',
      help: '每家合作中的供应商点「编辑」填合同号、合同开始 / 结束和结算周期；到期的先续签再派活。派遣类供应商还要核 AÜG 许可，许可和到期提醒在「外部顾问与合规」。' },
    { label: '结算单', sub: settle ? (settle.length ? `${period} ${settle.length} 份` : `${period} 还没生成`) : '到「结算 › 供应商」查看', n: settle ? nSettle('draft') : undefined, state: settle ? (settle.length ? (nSettle('draft') ? 'cur' : 'done') : active.length ? 'cur' : 'todo') : (active.length ? 'cur' : 'todo'), onClick: () => navigate('/settlements'),
      help: '到「结算」切到「供应商」页签 → 选月份 → 点「生成结算」：按该供应商员工已过账的工时汇总成一份结算单；核对后点「确认」。' },
    { label: '付款', sub: settle ? (nSettle('invoiced') ? `${nSettle('invoiced')} 份已收发票待付` : nSettle('paid') ? `${nSettle('paid')} 份已付` : '') : '', n: settle ? nSettle('invoiced') : undefined, state: settle ? (nSettle('invoiced') ? 'cur' : nSettle('paid') ? 'done' : 'todo') : 'todo', onClick: () => navigate('/settlements'),
      help: '收到供应商发票后在「结算 › 供应商」登记发票号和日期，付款后点「标记付款」；发票在「费用与票据」入账。' },
  ];

  return (
    <div>
      {!loading && (
        <ProcessGuide title="供应商的流程" page="供应商" path="/suppliers" token={token} steps={steps} jamAt={5}
          facts={{ 合作中: active.length, 没有合同号: noContract.length, 合同到期: expired.length, ...(settle ? { 本月结算单: settle.length, 已收发票待付: nSettle('invoiced') } : {}) }}
          warnings={expired.slice(0, 8).map(s => `${s.name} 合同 ${s.contract_end} 已到期`)} />
      )}
      <div className="ab">
        <input className="si" placeholder={t('sup.search')} value={search}
          onChange={e => setSearch(e.target.value)} />
        <div className="ml">
          {canEdit && <button className="b bga" onClick={openNew}>{t('sup.add')}</button>}
        </div>
      </div>

      <ListToolbar lt={lt} title="供应商" columns={COLS} token={token} dateLabel="合同开始" />
      {loading ? <Loading /> : (
        <div className="tw"><table>
          <thead><tr>
            <th>{t('sup.col_id')}</th><th>{t('sup.col_name')}</th><th>{t('sup.col_biz')}</th>
            <th>{t('sup.col_contact')}</th><th>{t('sup.col_phone')}</th>
            <th>{t('sup.col_email')}</th><th>{t('sup.col_rating')}</th>
            <th>{t('sup.col_status')}</th>{canEdit && <th></th>}
          </tr></thead>
          <tbody>{lt.rows.map(s => (
            <tr key={s.id}>
              <td className="mn tm">{s.id}</td>
              <td className="fw6">{s.name}</td>
              <td><StatusBadge value={s.biz_line} /></td>
              <td>{s.contact_person}</td>
              <td className="mn">{s.phone}</td>
              <td className="tm" style={{ fontSize:10 }}>{s.email}</td>
              <td><span style={{ color:s.rating==='A'?'var(--gn)':s.rating==='B'?'var(--og)':'var(--rd)',fontWeight:700 }}>{s.rating}</span></td>
              <td>
                <span className="bg" style={{
                  background: s.status === 'active' ? '#2dd4a01a' : '#f0526c1a',
                  color: s.status === 'active' ? '#2dd4a0' : '#f0526c',
                  border: `1px solid ${s.status === 'active' ? '#2dd4a033' : '#f0526c33'}`,
                }}>{s.status === 'active' ? '合作中' : '停止合作'}</span>
              </td>
              {canEdit && (
                <td style={{ display:'flex',gap:4 }}>
                  <button className="b bgh" style={{ fontSize:9 }} onClick={() => openEdit(s)}>{t('c.edit')}</button>
                  <button className="b bgr" style={{ fontSize:9 }} onClick={() => del(s.id)}>删除</button>
                </td>
              )}
            </tr>
          ))}
          {filtered.length === 0 && (
            <tr><td colSpan={9} style={{ textAlign:'center',color:'var(--tx3)',padding:20 }}>{t('c.no_data')}</td></tr>
          )}
          </tbody>
        </table></div>
      )}

      {editModal && (
        <Modal
          title={editModal === 'new' ? t('sup.add_title') : t('sup.edit_title')}
          onClose={() => setEditModal(null)}
          wide={editModal !== 'new'}
          footer={<>
            <button className="b bgh" onClick={() => setEditModal(null)}>{t('c.cancel')}</button>
            <button className="b bga" onClick={save}>{t('c.save')}</button>
          </>}
        >
          <div className="fr">
            <div className="fg ful"><label className="fl">{t('sup.f_name')}</label>
              <input className="fi" value={form.name||''} onChange={e => setForm({...form,name:e.target.value})} autoFocus /></div>
            <div className="fg"><label className="fl">{t('sup.f_biz')}</label>
              <select className="fsl" value={form.biz_line||'渊博'} onChange={e => setForm({...form,biz_line:e.target.value})}>
                <option>渊博</option><option>579</option>
              </select></div>
            <div className="fg"><label className="fl">{t('sup.f_contact')}</label>
              <input className="fi" value={form.contact_person||''} onChange={e => setForm({...form,contact_person:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('sup.f_phone')}</label>
              <input className="fi" value={form.phone||''} onChange={e => setForm({...form,phone:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('sup.f_email')}</label>
              <input className="fi" type="email" value={form.email||''} onChange={e => setForm({...form,email:e.target.value})} /></div>
            <div className="fg"><label className="fl">{t('sup.f_tax')}</label>
              <select className="fsl" value={form.tax_handle||'供应商自行报税'} onChange={e => setForm({...form,tax_handle:e.target.value})}>
                <option>供应商自行报税</option><option>我方代报税</option>
              </select></div>
            <div className="fg"><label className="fl">{t('sup.f_rating')}</label>
              <select className="fsl" value={form.rating||'B'} onChange={e => setForm({...form,rating:e.target.value})}>
                {RATINGS.map(r => <option key={r}>{r}</option>)}
              </select></div>
            <div className="fg"><label className="fl">{t('c.status')}</label>
              <select className="fsl" value={form.status||'active'} onChange={e => setForm({...form,status:e.target.value})}>
                <option value="active">合作中</option>
                <option value="inactive">停止合作</option>
              </select></div>
            <div className="fg ful"><label className="fl">{t('sup.f_notes')}</label>
              <textarea className="fta" value={form.notes||''} onChange={e => setForm({...form,notes:e.target.value})} /></div>
          </div>
          {editModal !== 'new' && (
            <div style={{ marginTop: 16 }}>
              <div className="mz-section" style={{ marginBottom: 6 }}>邮件往来（发给 / 收自这家供应商的邮件和信函）</div>
              <MailHistory token={token} type="supplier" id={editModal} name={form.name} email={form.email} label={form.name} />
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}
