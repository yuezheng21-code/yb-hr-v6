import COPY from '../i18n/login.json';
import { useState } from 'react';
import { ArrowRight } from 'lucide-react';
import { useLang, LangSwitcher } from '../context/LangContext.jsx';
import { Spinner } from '../components/Spinner.jsx';
import { loginWithPassword } from '../services/auth.js';
import { brandMotto, brandCompanyName, brandSystemName } from '../brand.js';
import { ENTRANCES, entranceText } from '../services/entrances.js';
import InstallApp from '../components/InstallApp.jsx';
import '../styles/landing.css';



export default function Login({ onLogin, srvReady = true, srvStatus = '' }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(false);
  const [entry, setEntry] = useState(() => new URLSearchParams(window.location.search).get('entry') || '');
  const { t, lang, ui } = useLang();
  const L = ['zh', 'de', 'en', 'ar'].includes(lang) ? lang : 'en';
  const recoveryLabel = ({ zh: '忘记密码？通过关联邮箱重置', en: 'Forgot password? Reset by email', de: 'Passwort per E-Mail zurücksetzen', ar: 'نسيت كلمة المرور؟ أعد تعيينها عبر البريد' })[lang] || 'Forgot password? Reset by email';

  /** Translate raw db_status keys from pollHealth into localised text. */
  const statusLabel = (raw) => ({
    waiting_for_database: t('c.db_waiting'), initializing_schema: t('c.db_init_schema'), seeding_data: t('c.db_seeding'),
    starting: t('c.starting'), connecting: t('c.connecting'), timeout: t('c.srv_timeout'), error: t('c.srv_error'),
  })[raw] || raw;
  const isSrvError = srvStatus === 'error' || srvStatus === 'timeout';

  const doLogin = async (e) => {
    e?.preventDefault();
    if (!username || !password) { setErr('login.err_empty'); return; }
    setLoading(true); setErr('');
    try {
      const r = await loginWithPassword(username, password);
      onLogin(r.token, r.user, entry || null);
    } catch (x) {
      setErr(x.sourceMessage || x.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="lg" data-no-i18n>
      <aside className="lg-side">
        <a href="/" className="lg-brand">
          <img src="/shenyi-mark.svg" alt="" />
          <span><b>{brandCompanyName(lang)}</b><small>{brandSystemName(lang)}</small></span>
        </a>
        <div className="lg-cap">{COPY[L].door}</div>
        <div className="lg-doors">
          {ENTRANCES.map(e => {
            const [title, sub] = entranceText(e, L);
            const Icon = e.icon;
            return (
              <div key={e.id} className="lg-door" style={{ cursor: 'default' }}>
                <span className="lg-ic"><Icon size={20} strokeWidth={1.5} /></span>
                <span className="lg-dt"><b>{title}</b><small>{sub}</small></span>
              </div>
            );
          })}
        </div>
        <div className="lg-cap" style={{ marginTop: 10 }}>{L === 'ar' ? 'تسجيل دخول واحد — يفتح النظام المساحة الخاصة بدورك بعد تسجيل الدخول.' : L === 'de' ? 'Ein Zugang – das System öffnet nach der Anmeldung den Bereich Ihrer Rolle.' : L === 'en' ? 'One sign-in – after login the system opens the area of your role.' : '一个入口——登录后系统按账号角色自动进入对应界面。'}</div>
        <div className="lg-motto">{brandMotto(lang)}</div>
      </aside>

      <main className="lg-main">
        <div className="lg-top"><a href="/">← {t('login.back_site')}</a><LangSwitcher /></div>
        <form className="lg-form" onSubmit={doLogin}>
          <h1>{t('login.title')}</h1>
          <p className="lg-hint">{COPY[L].any}</p>

          {(!srvReady || isSrvError) && (
            <div className={`lg-srv${isSrvError ? ' bad' : ''}`}>
              <b>{isSrvError ? t('c.srv_error') : t('c.starting')}</b>
              {srvStatus && !isSrvError && <span>{statusLabel(srvStatus)} · {t('c.first_run_hint')}</span>}
              {isSrvError && <button type="button" onClick={() => window.location.reload()}>{t('c.retry')}</button>}
            </div>
          )}

          <label className="lg-field"><span>{t('login.username')}</span>
            <input dir="ltr" value={username} autoFocus autoComplete="username" autoCapitalize="none" autoCorrect="off" spellCheck={false}
              onChange={e => { setUsername(e.target.value); setErr(''); }} /></label>
          <label className="lg-field"><span>{t('login.password')}</span>
            <input type="password" value={password} autoComplete="current-password" onChange={e => { setPassword(e.target.value); setErr(''); }} /></label>
          <button className="lg-go" disabled={loading || !srvReady}>
            {loading ? <Spinner /> : <>{t('login.btn')}{entry && ` · ${entranceText(ENTRANCES.find(x => x.id === entry) || ENTRANCES[0], L)[0]}`}<ArrowRight size={16} strokeWidth={1.6} /></>}
          </button>
          {err && <div className="lg-err">{err === 'login.err_empty' ? t(err) : ui(err)}</div>}
          <div className="lg-links"><span>{t('login.hint')}</span><a href="/forgot-password">{recoveryLabel}</a><InstallApp className="lg-install" /></div>
        </form>
      </main>
    </div>
  );
}
