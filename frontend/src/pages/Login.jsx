import { useState } from 'react';
import { useLang, LangSwitcher } from '../context/LangContext.jsx';
import { Spinner } from '../components/Spinner.jsx';
import { loginWithPassword } from '../services/auth.js';
import { brandMotto, brandCompanyName } from '../brand.js';

export default function Login({ onLogin, srvReady = true, srvStatus = '', srvErrDetail = '' }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(false);
  const { t, lang } = useLang();
  const recoveryLabel = ({ zh: '忘记密码？通过关联邮箱重置', en: 'Forgot password? Reset by email', de: 'Passwort per E-Mail zurücksetzen' })[lang] || 'Forgot password? Reset by email';
  const motto = brandMotto(lang);
  const companyName = brandCompanyName(lang);

  /** Translate raw db_status keys from pollHealth into localised text. */
  const statusLabel = (raw) => {
    const map = {
      'waiting_for_database': t('c.db_waiting'),
      'initializing_schema':  t('c.db_init_schema'),
      'seeding_data':         t('c.db_seeding'),
      'starting':             t('c.starting'),
      'connecting':           t('c.connecting'),
      'timeout':              t('c.srv_timeout'),
      'error':                t('c.srv_error'),
    };
    return map[raw] || raw;
  };

  const isSrvError = srvStatus === 'error' || srvStatus === 'timeout';

  const doLogin = async () => {
    if (!username || !password) { setErr(t('login.err_empty')); return; }
    setLoading(true); setErr('');
    try {
      const r = await loginWithPassword(username, password);
      onLogin(r.token, r.user);
    } catch (e) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ position:'fixed',inset:0,display:'flex',alignItems:'center',justifyContent:'center',background:'var(--bg)',zIndex:9999 }}>
      <div style={{ position:'relative',width:380,background:'var(--bg2)',border:'1px solid var(--bd)',borderRadius:'var(--R3)',padding:'32px',boxShadow:'var(--shadow)',animation:'fadeUp .3s ease' }}>
        <div style={{ position:'absolute',top:16,right:16 }}><LangSwitcher /></div>
        <a href="/" style={{ position:'absolute',top:-32,left:0,fontSize:12,color:'var(--tx3)',textDecoration:'none' }}>← {t('login.back_site')}</a>
        <div style={{ display:'flex',alignItems:'center',gap:12,marginBottom:24 }}>
          <div className="sb-logo" style={{ width:44,height:44 }}><img src="/shenyi-mark.svg" alt="" /></div>
          <div>
            <div style={{ fontSize:17,fontWeight:700 }}>{companyName}</div>
            <div style={{ fontSize:11,color:'var(--tx3)' }}>{t('login.title')} · {motto}</div>
          </div>
        </div>
        <div style={{ margin:'-12px 0 18px',fontSize:12,color:'var(--tx2)',lineHeight:1.5 }}>{t('login.access_hint')}</div>

        {(!srvReady || isSrvError) && (
          <div style={{ marginBottom:16,padding:'8px 12px',background: isSrvError ? 'color-mix(in srgb, var(--rd) 8%, transparent)' : 'color-mix(in srgb, var(--og) 8%, transparent)',border:`1px solid ${isSrvError ? 'color-mix(in srgb, var(--rd) 25%, transparent)' : 'color-mix(in srgb, var(--og) 25%, transparent)'}`,borderRadius:'var(--R2)',display:'flex',alignItems:'center',gap:8 }}>
            <span style={{ animation: isSrvError ? 'none' : 'spin 1s linear infinite',display:'inline-block',fontSize:14 }}>{isSrvError ? '⚠' : '⟳'}</span>
            <div style={{ flex:1 }}>
              <div style={{ fontSize:11,color: isSrvError ? 'var(--rd)' : 'var(--og)',fontWeight:600 }}>{isSrvError ? t('c.srv_error') : t('c.starting')}</div>
              {srvStatus && !isSrvError && <div style={{ fontSize:10,color:'var(--tx3)' }}>{statusLabel(srvStatus)}</div>}
              {!isSrvError && <div style={{ fontSize:9,color:'var(--tx3)',marginTop:2,opacity:.8 }}>{t('c.first_run_hint')}</div>}
              {isSrvError && <button className="b" style={{ marginTop:6,padding:'2px 10px',fontSize:10 }} onClick={() => window.location.reload()}>{t('c.retry')}</button>}
            </div>
          </div>
        )}

        <div style={{ marginBottom:12 }}>
          <label className="fl" style={{ display:'block',marginBottom:6 }}>{t('login.username')}</label>
          <input className="fi" value={username} onChange={e => { setUsername(e.target.value); setErr(''); }}
            onKeyDown={e => e.key === 'Enter' && doLogin()} autoFocus />
        </div>
        <div style={{ marginBottom:16 }}>
          <label className="fl" style={{ display:'block',marginBottom:6 }}>{t('login.password')}</label>
          <input className="fi" type="password" value={password} onChange={e => { setPassword(e.target.value); setErr(''); }}
            onKeyDown={e => e.key === 'Enter' && doLogin()} />
        </div>
        <button className="b bga bl" style={{ width:'100%' }} onClick={doLogin} disabled={loading || !srvReady}>
          {loading ? <Spinner /> : t('login.btn')}
        </button>
        <div style={{ marginTop:10,fontSize:11,color:'var(--tx3)',textAlign:'center' }}>{t('login.hint')}</div>
        <div style={{ marginTop:8,fontSize:12,textAlign:'center' }}><a href="/forgot-password" style={{ color:'var(--ac)',textDecoration:'none' }}>{recoveryLabel}</a></div>

        {err && <div style={{ marginTop:8,fontSize:11,color:'var(--rd)',textAlign:'center' }}>{err}</div>}
      </div>
    </div>
  );
}
