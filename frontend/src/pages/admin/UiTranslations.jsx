import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from '../../services/api.js';
import { useToast } from '../../context/ToastContext.jsx';
import { Loading } from '../../components/Spinner.jsx';
import ProcessGuide from '../../components/ProcessGuide.jsx';
import { setUiLanguage } from '../../services/uiTranslate.js';
import { useLang } from '../../context/LangContext.jsx';

const A = '/api/v1/i18n';
const LANGS = [['en', 'English'], ['de', 'Deutsch'], ['ar', 'العربية'], ['tr', 'Türkçe'], ['pl', 'Polski'], ['hu', 'Magyar'], ['vi', 'Tiếng Việt']];

/** 界面翻译 — every Chinese string of the interface, its translation per language, AI batch translation, review. */
export default function UiTranslations({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const { lang: uiLang } = useLang();
  const [stats, setStats] = useState(null);
  const [lang, setLang] = useState('en');
  const [q, setQ] = useState('');
  const [missing, setMissing] = useState(false);
  const [rows, setRows] = useState(null);
  const [busy, setBusy] = useState(false);
  const [edit, setEdit] = useState({});
  const loadStats = () => api(`${A}/admin/stats`, { token }).then(setStats).catch(e => toast(e.message, 'err'));
  const load = () => { setRows(null); api(`${A}/admin/entries?lang=${lang}&q=${encodeURIComponent(q)}&missing=${missing}`, { token }).then(setRows).catch(e => toast(e.message, 'err')); };
  useEffect(() => { loadStats(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const t = setTimeout(load, q ? 300 : 0); return () => clearTimeout(t); }, [lang, q, missing]); // eslint-disable-line react-hooks/exhaustive-deps

  const translate = async (langs) => {
    if (!window.confirm(`用 ${stats.provider_label || stats.provider} 翻译缺失的界面文字（${langs.join(' / ')}，每种最多 300 条）？额度用完会自动停下，稍后再点一次即可。`)) return;
    setBusy(true);
    try {
      const r = await api(`${A}/admin/translate`, { method: 'POST', token, body: { langs, limit: 300 } });
      toast(`已翻译：${Object.entries(r.done).map(([l, n]) => `${l} ${n} 条`).join('，') || '0 条'}${r.note ? `；${r.note}` : ''}`, r.note ? 'err' : 'ok');
      loadStats(); load(); if (uiLang !== 'zh') setUiLanguage(uiLang, token);
    } catch (e) { toast(e.message, 'err'); } finally { setBusy(false); }
  };
  const save = async (r, text, approved = true) => {
    try { await api(`${A}/admin/entries`, { method: 'PUT', token, body: { source_id: r.source_id, lang, text, approved } }); toast('已保存', 'ok'); setEdit(p => { const n = { ...p }; delete n[r.source_id]; return n; }); load(); loadStats(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const exportJson = async () => {
    try { const d = await api(`${A}/admin/export?lang=${lang}`, { token }); const blob = new Blob([JSON.stringify(d, null, 2)], { type: 'application/json' }); const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `ui_${lang}.json`; a.click(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const importJson = async (file) => {
    try { const entries = JSON.parse(await file.text()); const r = await api(`${A}/admin/import`, { method: 'POST', token, body: { lang, entries } }); toast(`已导入 ${r.imported} 条`, 'ok'); load(); loadStats(); }
    catch (e) { toast(e.message, 'err'); }
  };
  if (!stats) return <Loading />;
  const L = stats.languages;
  const core = ['en', 'de', 'ar'];
  const coreMissing = core.reduce((a, l) => a + (L[l]?.missing || 0), 0);
  const coreUnapproved = core.reduce((a, l) => a + ((L[l]?.translated || 0) - (L[l]?.approved || 0)), 0);
  const steps = [
    { label: '收集界面文字', sub: `${stats.sources} 条（运行时新发现 ${stats.runtime_sources}）`, state: 'done', help: '系统从源码里抽出所有中文界面文字；用户切换语言后页面上没翻译的文字也会自动报回来。' },
    { label: 'AI 供应商', sub: stats.provider ? `${stats.provider_label || stats.provider} · ${stats.model}` : '未配置', state: stats.provider ? 'done' : 'bad', help: stats.provider ? '已配置，可以批量翻译。' : `${stats.provider_reason}。到「系统设置 › 智能体模型（AI）」粘贴任一供应商的密钥（Gemini 有免费额度），测试连接后设为当前。`, onClick: stats.provider ? undefined : () => navigate('/settings') },
    { label: '批量翻译', sub: coreMissing ? `中 / 英 / 德 / 阿还缺 ${coreMissing} 条` : '英 / 德 / 阿已齐', state: coreMissing ? 'cur' : 'done', help: '点「翻译缺失（英 / 德 / 阿）」：每次最多 300 条 / 语言，免费额度用完会停下，过几分钟再点。' },
    { label: '抽查修正', sub: coreUnapproved ? `${coreUnapproved} 条待核` : '', state: coreUnapproved ? 'cur' : 'done', help: '按语言筛选，看高频词条（按出现次数排序）；不对的直接改，保存后立即生效。也可以导出 JSON 给翻译公司改完再导入。' },
    { label: '用户切换语言', state: 'done', help: '左下角语言切换：页面上的中文按词典实时替换；没翻译的保留中文并报回来。阿拉伯语自动右到左。' },
  ];
  return (
    <div className="mz">
      <div className="mz-head"><div><div className="mz-title">界面翻译</div>
        <div className="mz-sub">中文是源语言；英 / 德 / 阿是必须有的三种。AI 先翻、人再核，改一处全站生效。</div></div></div>
      <ProcessGuide title="界面翻译的流程" page="界面翻译" path="/ui-translations" token={token} steps={steps}
        facts={{ 源文本: stats.sources, ...Object.fromEntries(core.map(l => [l, `${L[l].translated}/${stats.sources}`])) }} />
      <div className="mz-card">
        <div className="mz-stats">
          <div className="mz-stat"><div className="mz-stat-v">{stats.sources}</div><div className="mz-stat-l">界面文字</div></div>
          {LANGS.map(([l, name]) => <div key={l} className="mz-stat"><div className="mz-stat-v" style={{ color: L[l].missing ? undefined : 'var(--gn)' }}>{L[l].translated}</div><div className="mz-stat-l">{name} · 已核 {L[l].approved}</div></div>)}
        </div>
        <div className="cb-actions" style={{ marginTop: 12 }}>
          <button className="mz-btn mz-btn-p" disabled={busy || !stats.provider} onClick={() => translate(['en', 'de', 'ar'])}>{busy ? '翻译中…' : '翻译缺失（英 / 德 / 阿）'}</button>
          <button className="mz-btn" disabled={busy || !stats.provider} onClick={() => translate([lang])}>只翻译 {LANGS.find(x => x[0] === lang)?.[1]}</button>
          <span className="mz-grow" />
          <button className="mz-btn" onClick={exportJson}>导出 {lang} JSON</button>
          <label className="mz-btn" style={{ cursor: 'pointer' }}>导入 {lang} JSON<input type="file" accept="application/json" hidden onChange={e => { const f = e.target.files[0]; e.target.value = ''; if (f) importJson(f); }} /></label>
        </div>
        {!stats.provider && <p className="mz-muted" style={{ marginTop: 8 }}>{stats.provider_reason}</p>}
      </div>
      <div className="mz-card" style={{ marginTop: 14 }}>
        <div className="cb-actions">
          <select className="mz-select" value={lang} onChange={e => setLang(e.target.value)}>{LANGS.map(([l, n]) => <option key={l} value={l}>{n}</option>)}</select>
          <input className="mz-input" placeholder="搜中文或译文…" value={q} onChange={e => setQ(e.target.value)} style={{ width: 240 }} />
          <label className="mz-muted" style={{ display: 'flex', gap: 6, alignItems: 'center' }}><input type="checkbox" checked={missing} onChange={e => setMissing(e.target.checked)} />只看没翻译的</label>
          <span className="mz-muted">按出现次数排序，最多 200 条</span>
        </div>
        {!rows ? <Loading /> : (
          <div className="mz-scroll" style={{ marginTop: 10 }}><table className="ws-t" style={{ width: '100%' }}>
            <thead><tr><th>中文</th><th>{LANGS.find(x => x[0] === lang)?.[1]}</th><th>来源</th><th>状态</th><th /></tr></thead>
            <tbody>{rows.map(r => {
              const v = edit[r.source_id] ?? r.text ?? '';
              return (
                <tr key={r.source_id}>
                  <td style={{ whiteSpace: 'normal', maxWidth: 360 }} data-no-i18n>{r.source}</td>
                  <td style={{ whiteSpace: 'normal', minWidth: 320 }} data-no-i18n><input className="mz-input" style={{ width: '100%' }} dir={lang === 'ar' ? 'rtl' : 'ltr'} value={v} placeholder="（没有翻译）" onChange={e => setEdit(p => ({ ...p, [r.source_id]: e.target.value }))} /></td>
                  <td className="mz-muted">{r.origin === 'runtime' ? `页面 ${r.page || ''}` : r.origin === 'seed' ? '内置' : '源码'} · {r.hits} 次</td>
                  <td>{r.text == null ? <span className="mj-tag warn">缺</span> : r.approved ? <span className="mj-tag ok">已核</span> : <span className="mj-tag">{r.provider}</span>}</td>
                  <td><div className="cb-actions">
                    {edit[r.source_id] != null && edit[r.source_id] !== (r.text ?? '') && <button className="mz-btn mz-btn-s mz-btn-p" onClick={() => save(r, edit[r.source_id])}>保存</button>}
                    {r.text && !r.approved && edit[r.source_id] == null && <button className="mz-btn mz-btn-s" onClick={() => save(r, r.text)}>确认</button>}
                  </div></td>
                </tr>
              );
            })}</tbody>
          </table></div>
        )}
      </div>
    </div>
  );
}
