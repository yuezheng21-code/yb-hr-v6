import { useState, useEffect } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { Loading } from '../components/Spinner.jsx';

const CAPTURE_DEFAULT = {
  recording_mode: 'mixed',
  source_priority: ['client_wms', 'warehouse_terminal', 'worker', 'subcontractor', 'manual'],
  time_rounding_minutes: 1,
  piece_unit_mapping: {},
  required_fields: {
    time: ['work_date', 'shift_id', 'start_at', 'end_at', 'break_minutes'],
    piece: ['work_date', 'task_ref', 'operation_code', 'quantity', 'unit'],
  },
  required_confirmations: ['worker', 'client', 'employer'],
  correction_requires_reason: true,
  subcontractor_scope: 'delivery_evidence_only',
};
const EXPORT_DEFAULT = {
  allowed_granularities: ['summary', 'operation', 'daily_operation'],
  default_granularity: 'daily_operation',
  visible_fields: ['date', 'warehouse', 'operation', 'unit', 'qty', 'hours', 'uph', 'efficiency', 'error_qty'],
  formats: ['xlsx', 'pdf', 'csv'],
};
const SETTLEMENT_DEFAULT = {
  detail_mode: 'summary',
  visible_fields: ['date', 'warehouse', 'operation', 'unit', 'qty', 'hours', 'client_amount'],
  formats: ['xlsx', 'pdf', 'csv'],
};
const GRANULARITIES = [
  ['summary', '仓库周期汇总'],
  ['operation', '按作业类型'],
  ['daily_operation', '按日 × 作业类型'],
];
const EXPORT_FIELDS = [
  ['date', '日期/期间'], ['warehouse', '仓库'], ['operation', '作业'], ['unit', '单位'],
  ['qty', '作业量'], ['hours', '统计工时'], ['uph', '时产'], ['efficiency', '效率'], ['error_qty', '差错量'],
];
const SETTLEMENT_FIELDS = [
  ['date', '日期/期间'], ['warehouse', '仓库'], ['operation', '结算项目'], ['unit', '单位'],
  ['qty', '结算数量'], ['hours', '统计工时'], ['client_amount', '估算金额'],
];
const profileSettings = (value, fallback) => ({ ...fallback, ...(value?.settings || {}) });

const RATE_FIELDS = [
  ['rate_hourly', '时薪'],
  ['rate_load_20gp', '装柜 20GP'],
  ['rate_unload_20gp', '卸柜 20GP'],
  ['rate_load_40gp', '装柜 40GP'],
  ['rate_unload_40gp', '卸柜 40GP'],
  ['rate_45hc', '45HC'],
];

export default function WarehouseRates({ token, user }) {
  const [warehouses, setWarehouses] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selWH, setSelWH] = useState(null);
  const [rates, setRates] = useState(null);
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({});
  const [captureText, setCaptureText] = useState(JSON.stringify(CAPTURE_DEFAULT, null, 2));
  const [exportProfile, setExportProfile] = useState(EXPORT_DEFAULT);
  const [settlementProfile, setSettlementProfile] = useState(SETTLEMENT_DEFAULT);
  const { t } = useLang();
  const canEdit = user?.role === 'admin';

  useEffect(() => {
    api('/api/v1/warehouses', { token }).then(whs => {
      setWarehouses(whs);
    }).finally(() => setLoading(false));
  }, [token]);

  const selectWH = async (code) => {
    setSelWH(code);
    setEditing(false);
    // V7 does not have a separate /rates endpoint — fetch warehouse details directly
    const r = await api(`/api/v1/warehouses/${code}`, { token }).catch(() => null);
    setRates(r);
    setForm(r || {});
    setCaptureText(JSON.stringify(profileSettings(r?.capture_profile, CAPTURE_DEFAULT), null, 2));
    setExportProfile(profileSettings(r?.client_export_profile, EXPORT_DEFAULT));
    setSettlementProfile(profileSettings(r?.settlement_profile, SETTLEMENT_DEFAULT));
  };

  const saveRates = async () => {
    let capture;
    try { capture = JSON.parse(captureText); }
    catch { window.alert('采集档案必须是有效 JSON'); return; }
    await api(`/api/v1/warehouses/${selWH}`, {
      method:'PUT',
      body:{ ...form, capture_profile:capture, client_export_profile:exportProfile, settlement_profile:settlementProfile },
      token,
    });
    setEditing(false);
    const r = await api(`/api/v1/warehouses/${selWH}`, { token }).catch(() => null);
    setRates(r);
    if (r) {
      setForm(r);
      setCaptureText(JSON.stringify(profileSettings(r.capture_profile, CAPTURE_DEFAULT), null, 2));
      setExportProfile(profileSettings(r.client_export_profile, EXPORT_DEFAULT));
      setSettlementProfile(profileSettings(r.settlement_profile, SETTLEMENT_DEFAULT));
    }
  };

  if (loading) return <Loading />;

  return (
    <div style={{ display:'flex', gap:12 }}>
      {/* WH list */}
      <div style={{ width:200, flexShrink:0 }}>
        <div style={{ fontSize:10,color:'var(--tx3)',marginBottom:8 }}>{t('wh.select')}</div>
        {warehouses.map(wh => (
          <div key={wh.code}
            onClick={() => selectWH(wh.code)}
            style={{
              padding:'10px 12px', borderRadius:'var(--R2)', cursor:'pointer', marginBottom:4,
              border: `1px solid ${selWH===wh.code?'var(--ac)':'var(--bd)'}`,
              background: selWH===wh.code?'color-mix(in srgb, var(--ac) 6%, transparent)':'var(--bg2)',
            }}
          >
            <div style={{ fontWeight:600, fontSize:12 }}>{wh.code}</div>
            <div style={{ fontSize:10,color:'var(--tx3)' }}>{wh.name}</div>
          </div>
        ))}
      </div>

      {/* Rates panel */}
      <div style={{ flex:1 }}>
        {selWH && rates && (
          <div className="cd">
            <div style={{ display:'flex',justifyContent:'space-between',marginBottom:12 }}>
              <div className="ct-t">{selWH} — 仓库与打卡配置</div>
              {canEdit && (!editing
                ? <button className="b bgh" onClick={() => setEditing(true)}>{t('wh.edit')}</button>
                : <div style={{ display:'flex',gap:6 }}>
                    <button className="b bgh" onClick={() => setEditing(false)}>{t('c.cancel')}</button>
                    <button className="b bga" onClick={saveRates}>{t('wh.f_save')}</button>
                  </div>
              )}
            </div>
            <div style={{ display:'grid',gridTemplateColumns:'1fr 1fr',gap:10,marginBottom:18 }}>
              <div className="fg" style={{ gridColumn:'1 / -1' }}>
                <label className="fl">仓库地址</label>
                {editing
                  ? <input className="fi" value={form.address || ''} onChange={e => setForm({...form,address:e.target.value})} />
                  : <div>{rates.address || '未填写'}</div>}
              </div>
              <div className="fg">
                <label className="fl">纬度 Latitude</label>
                {editing
                  ? <input className="fi" type="number" step="any" value={form.latitude ?? ''}
                      onChange={e => setForm({...form,latitude:e.target.value === '' ? null : Number(e.target.value)})} />
                  : <div className="mn">{rates.latitude ?? '未配置'}</div>}
              </div>
              <div className="fg">
                <label className="fl">经度 Longitude</label>
                {editing
                  ? <input className="fi" type="number" step="any" value={form.longitude ?? ''}
                      onChange={e => setForm({...form,longitude:e.target.value === '' ? null : Number(e.target.value)})} />
                  : <div className="mn">{rates.longitude ?? '未配置'}</div>}
              </div>
              <div className="fg">
                <label className="fl">打卡半径（米）</label>
                {editing
                  ? <input className="fi" type="number" min="50" max="10000" value={form.clock_radius_m ?? 1000}
                      onChange={e => setForm({...form,clock_radius_m:Number(e.target.value)})} />
                  : <div className="mn">{rates.clock_radius_m ?? 1000} m</div>}
              </div>
              <div className="fg" style={{ alignSelf:'end',fontSize:11,color:'var(--tx3)',lineHeight:1.5 }}>
                默认半径为 1000 米。员工打卡时将以此坐标和半径验证位置。
              </div>
            </div>
            {(rates.latitude == null || rates.longitude == null) && (
              <div style={{ marginBottom:16,padding:'8px 10px',fontSize:12,color:'var(--og)',background:'color-mix(in srgb, var(--og) 8%, transparent)',borderRadius:'var(--R2)' }}>
                请由管理员填写经纬度后启用该仓库的定位打卡。
              </div>
            )}
            <div style={{ fontSize:12,fontWeight:600,marginBottom:8 }}>结算价格</div>
            <div style={{ display:'grid',gridTemplateColumns:'1fr 1fr',gap:10 }}>
              {RATE_FIELDS.map(([key, label]) => (
                <div key={key} className="fg">
                  <label className="fl">{label}</label>
                  {editing
                    ? <input className="fi" type="number" step="0.01" value={form[key] ?? ''}
                        onChange={e => setForm({...form,[key]:e.target.value === '' ? null : Number(e.target.value)})} />
                    : <div style={{ fontVariantNumeric:'tabular-nums',fontWeight:500 }}>{rates[key] == null ? '—' : `€${rates[key]}`}</div>}
                </div>
              ))}
            </div>
          </div>
        )}
        {selWH && rates && (
          <div className="cd" style={{ marginTop:12 }}>
            <div className="ct-t" style={{ marginBottom:12 }}>仓库记录与披露档案</div>
            <div style={{ display:'grid',gridTemplateColumns:'1fr 1fr',gap:16 }}>
              <section>
                <div style={{ fontSize:12,fontWeight:600,marginBottom:6 }}>
                  终端采集规则 · v{rates.capture_profile?.version || 1}
                </div>
                <div style={{ fontSize:11,color:'var(--tx3)',lineHeight:1.5,marginBottom:6 }}>
                  按仓配置来源优先级、工时取整、计件单位、必填证据和三方核验。分包项目范围固定为履约/验收证据，不管理分包商员工工资。
                </div>
                {editing
                  ? <textarea className="fi" rows={14} value={captureText} onChange={e => setCaptureText(e.target.value)} style={{ fontFamily:'monospace',fontSize:11 }} />
                  : <pre style={{ whiteSpace:'pre-wrap',fontSize:10,background:'var(--bg)',padding:10,borderRadius:6,overflow:'auto' }}>{captureText}</pre>}
                <div style={{ fontSize:10,color:'var(--tx3)',marginTop:4 }}>
                  配置变更自动保存版本历史；具体 WMS 字段映射须在对应适配器接入时启用。
                </div>
              </section>
              <section>
                <div style={{ fontSize:12,fontWeight:600,marginBottom:6 }}>
                  甲方履约核对导出 · v{rates.client_export_profile?.version || 1}
                </div>
                <div style={{ fontSize:11,color:'var(--tx3)',marginBottom:6 }}>允许的默认下载粒度</div>
                {GRANULARITIES.map(([key,label]) => (
                  <label key={key} style={{ display:'block',fontSize:11,margin:'6px 0' }}>
                    <input type="checkbox" checked={exportProfile.allowed_granularities?.includes(key) || false}
                      disabled={!editing || (exportProfile.allowed_granularities?.length === 1 && exportProfile.allowed_granularities.includes(key))}
                      onChange={() => {
                        const current = exportProfile.allowed_granularities || [];
                        const next = current.includes(key) ? current.filter(x => x !== key) : [...current,key];
                        setExportProfile({ ...exportProfile, allowed_granularities:next,
                          default_granularity:next.includes(exportProfile.default_granularity) ? exportProfile.default_granularity : (next[0] || 'summary') });
                      }} /> {label}
                  </label>
                ))}
                <label className="fl" style={{ marginTop:8 }}>默认粒度</label>
                <select className="fi" disabled={!editing} value={exportProfile.default_granularity}
                  onChange={e => setExportProfile({ ...exportProfile, default_granularity:e.target.value })}>
                  {GRANULARITIES.filter(([key]) => exportProfile.allowed_granularities?.includes(key))
                    .map(([key,label]) => <option key={key} value={key}>{label}</option>)}
                </select>
                <div style={{ fontSize:11,fontWeight:600,marginTop:10 }}>甲方核对字段</div>
                {EXPORT_FIELDS.map(([key,label]) => (
                  <label key={key} style={{ display:'inline-flex',alignItems:'center',fontSize:10,margin:'5px 12px 0 0' }}>
                    <input type="checkbox" checked={exportProfile.visible_fields?.includes(key) || false}
                      disabled={!editing || key === 'warehouse'}
                      onChange={() => {
                        const current = exportProfile.visible_fields || [];
                        const next = current.includes(key) ? current.filter(x => x !== key) : [...current,key];
                        setExportProfile({ ...exportProfile, visible_fields:next });
                      }} /> {label}
                  </label>
                ))}
                <div style={{ fontSize:10,color:'var(--tx3)',marginTop:5 }}>甲方核对导出支持 XLSX 和 PDF；不含员工工资、供应商成本或利润。</div>
                <div style={{ fontSize:12,fontWeight:600,margin:'18px 0 6px' }}>
                  甲方结算披露 · v{rates.settlement_profile?.version || 1}
                </div>
                <label className="fl">金额粒度</label>
                <select className="fi" disabled={!editing} value={settlementProfile.detail_mode}
                  onChange={e => setSettlementProfile({ ...settlementProfile, detail_mode:e.target.value })}>
                  <option value="summary">仅周期汇总金额</option>
                  <option value="line">逐日 × 作业项金额</option>
                </select>
                <div style={{ fontSize:11,fontWeight:600,marginTop:10 }}>结算参考字段</div>
                {SETTLEMENT_FIELDS.map(([key,label]) => (
                  <label key={key} style={{ display:'inline-flex',alignItems:'center',fontSize:10,margin:'5px 12px 0 0' }}>
                    <input type="checkbox" checked={settlementProfile.visible_fields?.includes(key) || false}
                      disabled={!editing || key === 'warehouse' || key === 'client_amount'}
                      onChange={() => {
                        const current = settlementProfile.visible_fields || [];
                        const next = current.includes(key) ? current.filter(x => x !== key) : [...current,key];
                        setSettlementProfile({ ...settlementProfile, visible_fields:next });
                      }} /> {label}
                  </label>
                ))}
                <div style={{ fontSize:10,color:'var(--tx3)',marginTop:5 }}>该设置独立于员工工资、分包成本和内部毛利。</div>
              </section>
            </div>
          </div>
        )}
        {selWH && !rates && (
          <div style={{ textAlign:'center',padding:40,color:'var(--tx3)' }}>该仓库暂无价格配置</div>
        )}
        {!selWH && (
          <div style={{ textAlign:'center',padding:40,color:'var(--tx3)' }}>{t('wh.select')}</div>
        )}
      </div>
    </div>
  );
}
