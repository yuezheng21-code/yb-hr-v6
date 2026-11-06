import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { Modal } from './Modal.jsx';
import { useLang } from '../context/LangContext.jsx';

const A = '/api/v1/assistant';
const NEEDS_TEXT = { explain: '把页面上的提示原文或数字粘到这里', draft_message: '写消息的目的和事实：给谁、为什么、日期、金额……' };

/**
 * 问助手 — fixed skills (buttons), not free chat. Always answers: with Claude when the server has a key,
 * otherwise from the flow's own step texts (规则回答). Only what the page already shows is sent.
 */
export default function Assistant({ token, page, path, steps, facts, warnings }) {
  const { ui } = useLang();
  const [open, setOpen] = useState(false);
  const [meta, setMeta] = useState(null);
  const [skill, setSkill] = useState('next_step');
  const [q, setQ] = useState('');
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState(null);
  const [err, setErr] = useState('');

  useEffect(() => { if (open && !meta) api(`${A}/meta`, { token }).then(setMeta).catch(e => setErr(e.message)); }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async () => {
    setBusy(true); setErr(''); setRes(null);
    try {
      const context = { page, path, steps: (steps || []).map(s => ({ label: s.label, sub: s.sub, state: s.state, help: s.help })), facts: facts || {}, warnings: warnings || [] };
      setRes(await api(`${A}/ask`, { method: 'POST', token, body: { skill, page: page || '', path: path || (typeof window !== 'undefined' ? window.location.pathname : ''), question: q, context } }));
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const needsText = NEEDS_TEXT[skill] && q.trim().length < 2;
  return (
    <>
      <button type="button" className="mz-btn mz-btn-s as-btn" onClick={() => setOpen(true)} title={ui('按流程状态回答：该做什么、怎么做、有什么风险')}>{ui('✦ 问助手')}</button>
      {open && (
        <Modal title={`${ui('问助手')} · ${ui(page || '流程')}`} onClose={() => setOpen(false)}
          footer={<>
            {res && <button className="mz-btn" onClick={() => { try { navigator.clipboard.writeText(res.answer); } catch { /* clipboard blocked */ } }}>{ui('复制答案')}</button>}
            <button className="mz-btn" onClick={() => setOpen(false)}>{ui('关闭')}</button>
            <button className="mz-btn mz-btn-p" disabled={busy || needsText} onClick={run}>{ui(busy ? '思考中…' : '提问')}</button>
          </>}>
          <div className="as-chips">
            {(meta?.skills || []).map(s => (
              <button key={s.key} type="button" className={`as-chip${skill === s.key ? ' on' : ''}`} title={ui(s.hint)} onClick={() => { setSkill(s.key); setRes(null); }}>{ui(s.label)}</button>
            ))}
          </div>
          <textarea className="mz-input as-q" rows="3" value={q} onChange={e => setQ(e.target.value)}
            placeholder={ui(NEEDS_TEXT[skill] || '可以不填：直接点「提问」，助手按流程图的当前位置回答。也可以补充你的情况。')} />
          {meta && <div className="mz-muted" style={{ lineHeight: 1.6 }}>
            {meta.mode !== 'rules'
              ? ui('模型模式（{provider} · {model}）：只发送这个页面显示的流程状态和你写的文字，不发送个人银行或身份数据。', { provider: `\u2068${meta.provider_label || 'AI'}\u2069`, model: `\u2068${meta.model}\u2069` })
              : ui('规则模式：{reason}。答案来自流程图每一步的说明。', { reason: `\u2068${meta.reason}\u2069` })}
          </div>}
          {err && <div className="mj-tag bad" style={{ whiteSpace: 'normal', display: 'inline-block', marginTop: 8 }}>{ui(err)}</div>}
          {res && (
            <div style={{ marginTop: 10 }}>
              <div className="cb-actions" style={{ marginBottom: 6 }}>
                <span className={`mj-tag ${res.source !== 'rules' ? 'ok' : ''}`}>{res.source !== 'rules' ? <>{ui('模型')} · <bdi>{res.model}</bdi></> : ui('规则回答')}</span>
                {res.note && <span className="mz-muted" dir="auto">{res.note}</span>}
              </div>
              <div className="as-answer" dir="auto">{res.answer}</div>
              <div className="mz-muted" dir="auto" style={{ marginTop: 6, lineHeight: 1.6 }}>{res.disclaimer}</div>
            </div>
          )}
        </Modal>
      )}
    </>
  );
}
