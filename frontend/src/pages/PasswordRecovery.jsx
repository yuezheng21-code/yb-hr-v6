import { useState } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { useLang } from '../context/LangContext.jsx';
import { requestPasswordReset, confirmPasswordReset } from '../services/auth.js';

const COPY = {
  zh: {
    title: '重置 HR 系统密码', request: '输入账号关联邮箱，我们会发送重置链接。',
    email: '邮箱地址', send: '发送重置链接', password: '新密码（至少 12 位）',
    confirm: '再次输入新密码', save: '设置新密码', back: '返回登录',
    generic: '如果该邮箱已关联到有效账号，重置链接将发送至该邮箱。',
    done: '密码已更新，请使用新密码登录。', mismatch: '两次输入的密码不一致。',
    short: '密码至少需要 12 个字符。', error: '操作失败，请稍后重试。',
  },
  en: {
    title: 'Reset your HR password', request: 'Enter the email linked to your account. We will send a reset link.',
    email: 'Email address', send: 'Send reset link', password: 'New password (at least 12 characters)',
    confirm: 'Confirm new password', save: 'Set new password', back: 'Back to login',
    generic: 'If this email belongs to an active account, a reset link will be sent.',
    done: 'Password updated. You can now sign in with the new password.',
    mismatch: 'The passwords do not match.', short: 'Use at least 12 characters.', error: 'Request failed. Please try again.',
  },
  de: {
    title: 'HR-Passwort zurücksetzen', request: 'Geben Sie die mit Ihrem Konto verknüpfte E-Mail-Adresse ein.',
    email: 'E-Mail-Adresse', send: 'Link senden', password: 'Neues Passwort (mindestens 12 Zeichen)',
    confirm: 'Neues Passwort bestätigen', save: 'Passwort festlegen', back: 'Zurück zur Anmeldung',
    generic: 'Falls diese E-Mail zu einem aktiven Konto gehört, wird ein Link gesendet.',
    done: 'Passwort aktualisiert. Sie können sich jetzt anmelden.',
    mismatch: 'Die Passwörter stimmen nicht überein.', short: 'Mindestens 12 Zeichen verwenden.', error: 'Fehler. Bitte erneut versuchen.',
  },
};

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
    if (isReset && !token) { setError(text.error); return; }
    if (isReset && password.length < 12) { setError(text.short); return; }
    if (isReset && password !== confirm) { setError(text.mismatch); return; }
    setBusy(true);
    try {
      if (isReset) {
        await confirmPasswordReset(token, password);
        setComplete(true);
        setMessage(text.done);
      } else {
        await requestPasswordReset(email);
        setMessage(text.generic);
      }
    } catch {
      setError(text.error);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ position:'fixed', inset:0, display:'flex', alignItems:'center', justifyContent:'center', background:'var(--bg)', zIndex:9999 }}>
      <div style={{ width:380, maxWidth:'calc(100vw - 32px)', background:'var(--bg2)', border:'1px solid var(--bd)', borderRadius:'var(--R3)', padding:32, boxShadow:'var(--shadow)' }}>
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
            <input className="fi" type="email" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} required />
            <button className="b bga bl" style={{ width:'100%', marginTop:18 }} disabled={busy}>{busy ? '…' : text.send}</button>
          </form>
        ) : null}
        {message && <div role="status" style={{ marginTop:14, color:'var(--gn)', fontSize:13 }}>{message}</div>}
        {error && <div role="alert" style={{ marginTop:14, color:'var(--rd)', fontSize:13 }}>{error}</div>}
        <div style={{ marginTop:18, textAlign:'center', fontSize:12 }}>
          <a href="/login" style={{ color:'var(--ac)', textDecoration:'none' }}>{text.back}</a>
        </div>
      </div>
    </div>
  );
}
