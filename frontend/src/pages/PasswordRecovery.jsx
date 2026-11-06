import COPY from '../i18n/password-recovery.json';
import { useState } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { useLang, LangSwitcher } from '../context/LangContext.jsx';
import { requestPasswordReset, confirmPasswordReset } from '../services/auth.js';



export default function PasswordRecovery() {
  const location = useLocation();
  const [params] = useSearchParams();
  const { lang } = useLang();
  const text = COPY[lang] || COPY.en;
  const isReset = location.pathname === '/reset-password';
  const token = params.get('token') || new URLSearchParams(location.hash.slice(1)).get('token') || '';
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [complete, setComplete] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    setError('');
    setMessage('');
    if (isReset && !token) { setError('error'); return; }
    if (isReset && password.length < 12) { setError('short'); return; }
    if (isReset && password !== confirm) { setError('mismatch'); return; }
    setBusy(true);
    try {
      if (isReset) {
        await confirmPasswordReset(token, password);
        setComplete(true);
        setMessage('done');
      } else {
        await requestPasswordReset(email);
        setMessage('generic');
      }
    } catch {
      setError('error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div data-no-i18n style={{ position:'fixed', inset:0, display:'flex', alignItems:'center', justifyContent:'center', background:'var(--bg)', zIndex:9999 }}>
      <div style={{ width:380, maxWidth:'calc(100vw - 32px)', background:'var(--bg2)', border:'1px solid var(--bd)', borderRadius:'var(--R3)', padding:32, boxShadow:'var(--shadow)' }}>
        <LangSwitcher />
        <h1 style={{ fontSize:20, margin:'0 0 10px' }}>{text.title}</h1>
        {!isReset && <p style={{ color:'var(--tx3)', fontSize:13, lineHeight:1.5 }}>{text.request}</p>}
        {isReset && !complete ? (
          <form onSubmit={submit}>
            <label className="fl" style={{ display:'block', margin:'14px 0 6px' }}>{text.password}</label>
            <input className="fi" type="password" autoComplete="new-password" value={password} onChange={e => setPassword(e.target.value)} maxLength={72} required />
            <label className="fl" style={{ display:'block', margin:'14px 0 6px' }}>{text.confirm}</label>
            <input className="fi" type="password" autoComplete="new-password" value={confirm} onChange={e => setConfirm(e.target.value)} required />
            <button className="b bga bl" style={{ width:'100%', marginTop:18 }} disabled={busy}>{busy ? '…' : text.save}</button>
          </form>
        ) : !isReset ? (
          <form onSubmit={submit}>
            <label className="fl" style={{ display:'block', margin:'14px 0 6px' }}>{text.email}</label>
            <input className="fi" dir="ltr" type="email" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} required />
            <button className="b bga bl" style={{ width:'100%', marginTop:18 }} disabled={busy}>{busy ? '…' : text.send}</button>
          </form>
        ) : null}
        {message && <div role="status" style={{ marginTop:14, color:'var(--gn)', fontSize:13 }}>{text[message]}</div>}
        {error && <div role="alert" style={{ marginTop:14, color:'var(--rd)', fontSize:13 }}>{text[error]}</div>}
        <div style={{ marginTop:18, textAlign:'center', fontSize:12 }}>
          <a href="/login" style={{ color:'var(--ac)', textDecoration:'none' }}>{text.back}</a>
        </div>
      </div>
    </div>
  );
}
