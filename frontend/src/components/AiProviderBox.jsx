import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';

const A = '/api/v1/admin/ai';

/**
 * 智能体模型（AI）— the admin pastes a model key here instead of Railway variables.
 * One row per provider: key (never shown again, only ····xxxx), model, base_url for custom endpoints,
 * 保存 / 测试连接 / 设为当前 / 清除密钥. Reads and writes /api/v1/admin/ai (admin only).
 */
export default function AiProviderBox({ token }) {
  const showToast = useToast();
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [drafts, setDrafts] = useState({});   // { provider: { api_key, model, base_url, adv } }
  const [busy, setBusy] = useState('');       // `${provider}:${action}`

  const load = () => api(A, { token }).then(d => { setData(d); setErr(''); }).catch(e => setErr(e.message));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const draft = p => drafts[p] || {};
  const setDraft = (p, patch) => setDrafts(d => ({ ...d, [p]: { ...(d[p] || {}), ...patch } }));
  const dirty = p => { const d = draft(p); return !!(d.api_key || d.model !== undefined || d.base_url !== undefined); };

  const bodyOf = p => {
    const d = draft(p); const body = {};
    if (d.api_key) body.api_key = d.api_key;
    if (d.model !== undefined) body.model = d.model;
    if (d.base_url !== undefined) body.base_url = d.base_url;
    return body;
  };
  const run = async (p, action, fn) => {
    setBusy(`${p}:${action}`);
    try { await fn(); } catch (e) { showToast(e.message, 'err'); } finally { setBusy(''); }
  };
  const save = (p, extra = {}, quiet = false) => run(p, 'save', async () => {
    await api(`${A}/${p}`, { method: 'PUT', body: { ...bodyOf(p), ...extra }, token });
    setDrafts(d => ({ ...d, [p]: { adv: d[p]?.adv } }));
    if (!quiet) showToast(extra.active ? '已设为当前使用的模型' : '已保存');
    await load();
  });
  const test = p => run(p, 'test', async () => {
    if (dirty(p)) await api(`${A}/${p}`, { method: 'PUT', body: bodyOf(p), token });   // save first, then test what was saved
    setDrafts(d => ({ ...d, [p]: { adv: d[p]?.adv } }));
    const r = await api(`${A}/${p}/test`, { method: 'POST', token });
    showToast(r.ok ? `连接成功 · ${(r.latency_ms / 1000).toFixed(1)} 秒 · ${r.model}` : `连接失败：${r.error}`, r.ok ? 'ok' : 'err');
    await load();
  });
  const activate = p => save(p, { active: true });
  const clear = p => run(p, 'clear', async () => {
    if (!window.confirm('清除这个供应商保存的密钥？清除后如果它是当前使用的模型，系统会回到环境变量或规则模式。')) return;
    await api(`${A}/${p}`, { method: 'DELETE', token });
    setDrafts(d => ({ ...d, [p]: {} }));
    showToast('密钥已清除');
    await load();
  });

  const r = data?.resolved;
  const status = !data ? '' : r?.provider
    ? `当前生效：${r.label} · ${r.model}${r.source === 'db' ? ' · 来自后台设置' : ' · 来自运行环境变量'}`
    : `规则模式（没有可用密钥）${r?.reason ? `：${r.reason}` : ''}`;

  return (
    <div className="mz-card" style={{ marginBottom: 12 }}>
      <div className="mz-card-t" style={{ marginBottom: 6 }}>智能体模型（AI）</div>
      <div className="mz-hint" style={{ marginBottom: 8, lineHeight: 1.7 }}>
        三步：① 到供应商网站申请密钥 ② 粘贴到对应行并保存 ③ 点「测试连接」，再点「设为当前」。不用进 Railway。
        密钥加密保存，保存后不会再显示（只显示末 4 位）；助手「问助手」和「界面翻译」都用这里设的模型。
      </div>
      {err && <div className="mj-tag bad" style={{ whiteSpace: 'normal', display: 'inline-block', marginBottom: 8 }}>{err}</div>}
      {data && (
        <div style={{ marginBottom: 8, fontSize: 12 }}>
          <span className={`mj-tag ${r?.provider ? 'ok' : 'warn'}`} style={{ whiteSpace: 'normal' }}>{status}</span>
          {data.assistant_enabled === false && <span className="mz-muted" style={{ marginLeft: 8 }}>注意：下面「assistant_enabled」关闭时助手只给规则回答。</span>}
        </div>
      )}
      {!data && !err && <div className="mz-muted">加载中…</div>}
      {(data?.providers || []).map(p => {
        const d = draft(p.key);
        const showUrl = p.key === 'custom' || d.adv;
        const b = act => busy === `${p.key}:${act}`;
        const anyBusy = busy.startsWith(`${p.key}:`);
        return (
          <div key={p.key} className="mz-row" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 13, fontWeight: 600 }}>{p.label}</span>
              <span className={`mj-tag ${p.free ? 'ok' : ''}`}>{p.free ? '有免费额度' : '按量付费'}</span>
              {p.active && <span className="mj-tag ok">✓ 当前</span>}
              {p.configured && <span className="mz-muted">已保存密钥 ····{p.key_hint}</span>}
              {!p.configured && p.env_key && <span className="mz-muted">密钥来自运行环境变量</span>}
              {p.last_test_at && (
                <span className="mz-muted" style={{ color: p.last_test_ok ? 'var(--ok)' : 'var(--bad)' }}>
                  {p.last_test_ok ? '✓' : '✗'} {p.last_test_note}
                </span>
              )}
            </div>
            <div className="mz-hint">{p.help}</div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8 }}>
              <label className="mz-field"><span>密钥</span>
                <input className="mz-input" type="password" autoComplete="new-password" spellCheck={false}
                  placeholder={p.configured ? `已保存 ····${p.key_hint}` : '粘贴密钥'}
                  value={d.api_key ?? ''} onChange={e => setDraft(p.key, { api_key: e.target.value })} />
              </label>
              <label className="mz-field"><span>模型{p.needs_model ? '（必填）' : '（留空用默认）'}</span>
                <input className="mz-input" spellCheck={false} placeholder={p.default_model || '填模型 ID'}
                  value={d.model ?? p.model ?? ''} onChange={e => setDraft(p.key, { model: e.target.value })} />
              </label>
              {showUrl && (
                <label className="mz-field"><span>接口地址 base_url{p.key === 'custom' ? '（必填）' : ''}</span>
                  <input className="mz-input" spellCheck={false} placeholder="https://…"
                    value={d.base_url ?? p.base_url ?? ''} onChange={e => setDraft(p.key, { base_url: e.target.value })} />
                </label>
              )}
            </div>
            <div className="mz-actions" style={{ justifyContent: 'flex-end' }}>
              {p.key !== 'custom' && <button type="button" className="mz-btn mz-btn-s" onClick={() => setDraft(p.key, { adv: !d.adv })}>{d.adv ? '收起高级' : '高级'}</button>}
              <button type="button" className="mz-btn mz-btn-s" disabled={anyBusy || !dirty(p.key)} onClick={() => save(p.key)}>{b('save') ? '保存中…' : '保存'}</button>
              <button type="button" className="mz-btn mz-btn-s" disabled={anyBusy || (!p.configured && !p.env_key && !d.api_key)} onClick={() => test(p.key)}>{b('test') ? '测试中…' : '测试连接'}</button>
              <button type="button" className={`mz-btn mz-btn-s${p.active ? ' mz-btn-p' : ''}`} disabled={anyBusy || p.active || (!p.configured && !p.env_key && !d.api_key)} onClick={() => activate(p.key)}>{p.active ? '✓ 当前' : '设为当前'}</button>
              {p.configured && <button type="button" className="mz-btn mz-btn-s" disabled={anyBusy} onClick={() => clear(p.key)}>清除密钥</button>}
            </div>
          </div>
        );
      })}
      <div className="mz-hint" style={{ marginTop: 8 }}>优先级：后台设置里「设为当前」的供应商 › 运行环境变量 › 规则模式。每次保存、测试、清除都记审计日志（只记末 4 位）。</div>
    </div>
  );
}
