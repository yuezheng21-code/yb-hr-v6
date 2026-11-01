import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import Assistant from '../components/Assistant.jsx';

const A = '/api/v1/knowledge';

/**
 * 企业研究 / 知识库 — every operating manual, research paper and template guide in one place, grouped by topic,
 * each linked to the system pages and document templates it talks about. Purpose: 提效 · 降本 · 合规 · 减错.
 */
export default function Research({ token, user }) {
  const toast = useToast();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const key = params.get('doc') || '';
  const [q, setQ] = useState('');
  const [cat, setCat] = useState('');
  const [data, setData] = useState(null);
  const [doc, setDoc] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => api(`${A}${q ? `?q=${encodeURIComponent(q)}` : ''}`, { token }).then(setData).catch(e => toast(e.message, 'err')), q ? 350 : 0);
    return () => clearTimeout(t);
  }, [q]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!key) { setDoc(null); return; }
    setBusy(true);
    api(`${A}/${key}`, { token }).then(setDoc).catch(e => { toast(e.message, 'err'); setDoc(null); }).finally(() => setBusy(false));
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps

  const groups = useMemo(() => {
    if (!data) return [];
    return data.categories.map(c => ({ ...c, docs: data.docs.filter(d => d.category === c.key) })).filter(c => c.docs.length && (!cat || c.key === cat));
  }, [data, cat]);
  const open = k => setParams(k ? { doc: k } : {});
  if (!data) return <Loading />;
  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">企业研究 / 知识库</div>
          <div className="mz-sub">操作手册、研究和模板指南一处看：用工模式、工资财务、财税、法务合规、安全与健康、学徒、集团结构、现场运营——目的只有一个：提效 · 降本 · 合规 · 减错</div></div>
        <div className="cb-actions">
          <input className="mz-input" placeholder="搜标题、摘要或全文…" value={q} onChange={e => setQ(e.target.value)} style={{ width: 240 }} />
          <select className="mz-select" value={cat} onChange={e => setCat(e.target.value)}><option value="">全部主题</option>{data.categories.map(c => <option key={c.key} value={c.key}>{c.label}</option>)}</select>
        </div>
      </div>
      <div className="kb">
        <aside className="kb-side">
          {groups.map(g => (
            <div key={g.key} className="kb-group">
              <div className="kb-cat"><b>{g.label}</b><span className="mz-muted">{g.sub}</span></div>
              {g.docs.map(d => (
                <button key={d.key} type="button" className={`kb-item${d.key === key ? ' on' : ''}${d.available ? '' : ' off'}`} onClick={() => open(d.key)} disabled={!d.available}>
                  <span>{d.title}</span>
                  {!!d.templates.length && <span className="mz-muted">{d.templates.length} 个模板</span>}
                </button>
              ))}
            </div>
          ))}
          {!groups.length && <div className="mz-empty">没有匹配的文档</div>}
        </aside>
        <main className="kb-main mz-card">
          {!key && <Intro data={data} open={open} />}
          {key && busy && <Loading />}
          {key && !busy && doc && (
            <>
              <div className="kb-doc-h">
                <div><div className="kb-doc-t">{doc.title}</div><div className="mz-muted" style={{ lineHeight: 1.6 }}>{doc.summary}</div></div>
                <div className="cb-actions">
                  <Assistant token={token} page={doc.title} path={`/research?doc=${doc.key}`} steps={doc.toc.filter(t => t.level === 2).map(t => ({ label: t.text, state: 'todo', help: `见文档「${doc.title}」的这一节` }))}
                    facts={{ 文档: doc.title, 主题: data.categories.find(c => c.key === doc.category)?.label, 章节: doc.toc.filter(t => t.level === 2).map(t => t.text).join(' / ') }} warnings={[]} />
                  <button type="button" className="mz-btn mz-btn-s" onClick={() => window.print()}>打印</button>
                </div>
              </div>
              {(doc.pages.length > 0 || doc.templates.length > 0) && (
                <div className="kb-links">
                  {doc.pages.map(p => <button key={p.path} type="button" className="mz-btn mz-btn-s" onClick={() => navigate(p.path)}>→ {p.label}</button>)}
                  {doc.templates.map(c => <button key={c} type="button" className="mz-btn mz-btn-s kb-tpl" title="打开模板" onClick={() => navigate(c.startsWith('KUNDE_') || c.startsWith('KONZERN_') || c.startsWith('FINANZAMT_') ? '/group?tab=templates' : '/templates')}>📄 {c}</button>)}
                </div>
              )}
              {doc.toc.length > 3 && (
                <nav className="kb-toc">{doc.toc.map(t => <a key={t.id} href={`#${t.id}`} className={t.level === 3 ? 'sub' : ''} onClick={e => { e.preventDefault(); document.getElementById(t.id)?.scrollIntoView({ behavior: 'smooth', block: 'start' }); }}>{t.text}</a>)}</nav>
              )}
              <article className="kb-article" dangerouslySetInnerHTML={{ __html: doc.html }} />
            </>
          )}
        </main>
      </div>
    </div>
  );
}

function Intro({ data, open }) {
  const starters = [
    ['casual_three', '客户临时加量，怎么用人最省又合法？'], ['finance_ops', '每个月工资怎么出，Zeitkonto 怎么用？'],
    ['risk_events', '稽查、事故、罢工、工资晚发——出事了怎么办？'], ['advisors', '要不要自己设安全员 / 企业医生，找哪家律所？'],
    ['group_no_entity', '三家公司没有集团主体，怎么处理？'], ['ausbildung', '招学徒要什么资质，能省多少？'],
    ['factoring', '客户回款慢，保理和信用保险怎么选？'], ['flows_assistant', '每个页面上的流程块和问助手怎么用？'],
  ].filter(([k]) => data.docs.some(d => d.key === k && d.available));
  return (
    <div>
      <div className="kb-doc-t">从一个问题开始</div>
      <div className="kb-starters">{starters.map(([k, label]) => <button key={k} type="button" className="kb-starter" onClick={() => open(k)}>{label}</button>)}</div>
      <p className="mz-muted" style={{ lineHeight: 1.7, marginTop: 14 }}>
        左边按主题选文档；每篇文档上方有它讲到的系统页面和合同 / 文书模板，点了直接去做。文档里的数字和法条按写作日期为准，每年 1 月对照「政策变更」页更新。
        看不懂的地方点「✦ 问助手」。
      </p>
    </div>
  );
}
