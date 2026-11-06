import T from '../i18n/public-site.json';
import { useState, useEffect } from 'react';
import { uiText } from '../i18n/uiText.js';
import { useLang } from '../context/LangContext.jsx';
import { brandMotto, brandSystemName, brandCompanyName, brandShortName } from '../brand.js';
import { ArrowRight, LogIn } from 'lucide-react';
import { ENTRANCES, entranceText } from '../services/entrances.js';
import '../styles/landing.css';

/*
 * Public website: concise company services, separate company/candidate entry points,
 * business inquiry → leads, job application → talent pool, and the login entry. No auth required.
 */


const SVC_KEYS = ['amazon', 'temu', 'container', 'warehouse', 'project', 'leasing', 'operations'];

async function post(path, body, isForm) {
  const res = await fetch(path, isForm ? { method: 'POST', body } : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    throw new Error(Array.isArray(d) ? d.map(x => x.loc?.slice(-1)[0] + ': ' + x.msg).join('; ') : d || res.statusText);
  }
  return data;
}

export default function Landing({ onLogin }) {
  const { lang, setLang } = useLang();
  const L = ['zh', 'de', 'en', 'ar'].includes(lang) ? lang : 'en';
  const motto = brandMotto(lang);
  const systemName = brandSystemName(lang);
  const t = T[L];
  const [info, setInfo] = useState(null);
  const [menu, setMenu] = useState(false);
  const [job, setJob] = useState(null);
  useEffect(() => { fetch('/api/v1/public/info').then(r => (r.ok ? r.json() : null)).then(setInfo).catch(() => {}); }, []);
  useEffect(() => { document.title = `${brandCompanyName(lang)} · ${systemName}`; }, [systemName]);

  const go = (id) => { setMenu(false); document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' }); };
  const c = info?.company || {};
  const name = brandShortName(lang);

  return (
    <div className="lp" data-no-i18n>
      <header className="lp-nav">
        <div className="lp-wrap lp-nav-in">
          <button className="lp-brand" onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })}>
            <span className="lp-logo"><img src="/shenyi-mark.svg" alt="" /></span><span className="lp-brand-copy"><strong>{name}</strong><small>{motto}</small></span>
          </button>
          <nav className={`lp-links ${menu ? 'open' : ''}`}>
            {['services', 'approach', 'business', 'jobs'].map(k => <button key={k} onClick={() => go(k)}>{t.nav[k]}</button>)}
          </nav>
          <div className="lp-nav-r">
            <select className="lp-lang" value={L} onChange={e => setLang(e.target.value)} aria-label={uiText('语言', lang)}>
              <option value="ar">العربية</option><option value="de">Deutsch</option><option value="en">English</option><option value="zh">中文</option>
            </select>
            <button className="lp-btn lp-btn-s" onClick={() => onLogin()}>{t.nav.login}</button>
            <button className="lp-burger" aria-label={uiText('打开菜单', lang)} onClick={() => setMenu(!menu)}>☰</button>
          </div>
        </div>
      </header>

      <section className="lp-hero">
        <div className="lp-wrap lp-hero-in">
          <div className="lp-hero-copy">
            <div className="lp-kicker">{t.hero.kicker}</div>
            <div className="lp-motto">{motto}</div>
            <h1>{t.hero.title}</h1>
            <p>{t.hero.sub}</p>
            <div className="lp-cta">
              <button className="lp-btn lp-btn-p" onClick={() => go('business')}>{t.hero.cta1}</button>
              <button className="lp-btn" onClick={() => go('jobs')}>{t.hero.cta2}</button>
            </div>
          </div>
          <div className="lp-doors" aria-label={t.nav.login}>
            <div className="lp-doors-cap">{t.nav.login}</div>
            <button className="lp-door" onClick={() => onLogin()}>
              <span className="lp-door-ic"><LogIn size={20} strokeWidth={1.5} /></span>
              <span className="lp-door-t"><b>{t.nav.login}</b><small>{ENTRANCES.map(e => entranceText(e, L)[0]).join(' · ')}</small></span>
              <ArrowRight className="lp-door-go" size={16} strokeWidth={1.5} />
            </button>
            <div className="lp-door-note">{L === 'ar' ? 'تسجيل دخول واحد: يفتح النظام المساحة المناسبة لدور حسابك بعد تسجيل الدخول.' : L === 'de' ? 'Ein Zugang für alle: nach der Anmeldung öffnet das System den Bereich Ihrer Rolle.' : L === 'en' ? 'One sign-in for everyone: after login the system opens the area of your role.' : '一个入口：登录后系统按账号角色自动进入对应界面。'}</div>
          </div>
        </div>
      </section>

      <section id="audiences" className="lp-sec lp-alt lp-audience">
        <div className="lp-wrap">
          <h2>{t.audience.title}</h2>
          <div className="lp-grid2">
            <article className="lp-card lp-audience-card">
              <div className="lp-num">01 · {t.nav.business}</div>
              <h3>{t.business.title}</h3>
              <p>{t.audience.company}</p>
              <button className="lp-btn lp-btn-p" onClick={() => go('business')}>{t.hero.cta1} →</button>
            </article>
            <article className="lp-card lp-audience-card">
              <div className="lp-num">02 · {t.nav.jobs}</div>
              <h3>{t.jobs.title}</h3>
              <p>{t.audience.candidate}</p>
              <button className="lp-btn" onClick={() => go('jobs')}>{t.hero.cta2} →</button>
            </article>
          </div>
        </div>
      </section>

      <section id="services" className="lp-sec">
        <div className="lp-wrap">
          <h2>{t.services.title}</h2><p className="lp-sub">{t.services.sub}</p>
          <div className="lp-grid2">
            {t.services.items.map(([h, d], i) => (
              <div key={h} className="lp-card"><div className="lp-num">0{i + 1}</div><h3>{h}</h3><p>{d}</p></div>
            ))}
          </div>
        </div>
      </section>

      <section id="approach" className="lp-sec">
        <div className="lp-wrap">
          <h2>{t.approach.title}</h2>
          <p className="lp-lead">{t.approach.lead}</p>
          <div className="lp-grid3 lp-process">
            {t.approach.steps.map(([n, title, detail]) => (
              <div key={n} className="lp-card lp-process-card">
                <div className="lp-num">{n}</div>
                <h3>{title}</h3>
                <p>{detail}</p>
              </div>
            ))}
          </div>
          <p className="lp-note">{t.approach.compliance}</p>
        </div>
      </section>

      <section id="business" className="lp-sec">
        <div className="lp-wrap lp-split">
          <div><h2>{t.business.title}</h2><p className="lp-sub">{t.business.sub}</p>
            {(c.phone || c.email) && <div className="lp-contact">{c.phone && <div>☎ {c.phone}</div>}{c.email && <div>✉ <a href={`mailto:${c.email}`}>{c.email}</a></div>}</div>}
          </div>
          <InquiryForm t={t} lang={L} />
        </div>
      </section>

      <section id="jobs" className="lp-sec lp-alt">
        <div className="lp-wrap lp-split">
          <div>
            <h2>{t.jobs.title}</h2><p className="lp-sub">{t.jobs.sub}</p>
            <div className="lp-h4">{t.jobs.open}</div>
            {!info?.jobs?.length ? <p className="lp-muted">{t.jobs.none}</p> : (
              <div className="lp-jobs">
                {info.jobs.map(j => (
                  <div key={j.id} className={`lp-job ${job?.id === j.id ? 'on' : ''}`}>
                    <div><b>{j.position || '—'}</b><div className="lp-muted">{[j.location, j.shift, j.start_date && `${t.jobs.from} ${j.start_date}`, `${j.headcount} ${t.jobs.people}`].filter(Boolean).join(' · ')}</div></div>
                    <button className="lp-btn lp-btn-s" onClick={() => { setJob(j); document.getElementById('apply-form')?.scrollIntoView({ behavior: 'smooth', block: 'center' }); }}>{t.jobs.apply}</button>
                  </div>
                ))}
              </div>
            )}
          </div>
          <ApplyForm t={t} job={job} clearJob={() => setJob(null)} />
        </div>
      </section>

      <footer className="lp-foot">
        <div className="lp-wrap lp-foot-in">
          <div><b>{name}</b>{c.address && <div>{c.address}</div>}{c.phone && <div>{c.phone}</div>}{c.email && <div>{c.email}</div>}</div>
          <div className="lp-foot-links">
            <button onClick={() => onLogin()}>{t.footer.staff}</button>
            <button onClick={() => go('business')}>{t.footer.contact}</button>
          </div>
          <div className="lp-muted">© {new Date().getFullYear()} {name}. {t.footer.rights}</div>
        </div>
      </footer>
    </div>
  );
}

function Field({ label, children, wide }) {
  return <label className={`lp-field ${wide ? 'wide' : ''}`}><span>{label}</span>{children}</label>;
}

function InquiryForm({ t, lang }) {
  const b = t.business;
  const empty = { company: '', contact_name: '', email: '', phone: '', location: '', services: [], headcount: '', volume: '', start_date: '', duration: '', shifts: '', message: '', consent: false, website: '' };
  const [f, setF] = useState(empty);
  const [state, setState] = useState({});
  const set = (k, v) => setF({ ...f, [k]: v });
  const submit = async (e) => {
    e.preventDefault();
    setState({ busy: true });
    try {
      const body = { ...f, language: lang, headcount: f.headcount ? Number(f.headcount) : null, start_date: f.start_date || null };
      const r = await post('/api/v1/public/inquiry', body);
      setState({ done: true, ref: r.ref || '' }); setF(empty);
    } catch (x) { setState({ err: x.message }); }
  };
  if (state.done) return <div className="lp-form lp-done">✓ {b.done}<bdi>{state.ref}</bdi></div>;
  return (
    <form className="lp-form" onSubmit={submit}>
      <Field label={b.company}><input required minLength={2} value={f.company} onChange={e => set('company', e.target.value)} /></Field>
      <Field label={b.contact}><input required minLength={2} value={f.contact_name} onChange={e => set('contact_name', e.target.value)} /></Field>
      <Field label={b.email}><input required dir="ltr" type="email" value={f.email} onChange={e => set('email', e.target.value)} /></Field>
      <Field label={b.phone}><input dir="ltr" type="tel" value={f.phone} onChange={e => set('phone', e.target.value)} /></Field>
      <Field label={b.services} wide>
        <div className="lp-chips">
          {SVC_KEYS.map(k => (
            <button type="button" key={k} className={f.services.includes(k) ? 'on' : ''}
              onClick={() => set('services', f.services.includes(k) ? f.services.filter(x => x !== k) : [...f.services, k])}>{t.svc[k]}</button>
          ))}
        </div>
      </Field>
      <Field label={b.location}><input value={f.location} onChange={e => set('location', e.target.value)} /></Field>
      <Field label={b.headcount}><input type="number" min="1" value={f.headcount} onChange={e => set('headcount', e.target.value)} /></Field>
      <Field label={b.volume} wide><input value={f.volume} onChange={e => set('volume', e.target.value)} /></Field>
      <Field label={b.start}><input type="date" value={f.start_date} onChange={e => set('start_date', e.target.value)} /></Field>
      <Field label={b.duration}><select value={f.duration} onChange={e => set('duration', e.target.value)}><option value="">—</option>{b.durations.map((d, i) => <option key={i} value={T.de.business.durations[i]}>{d}</option>)}</select></Field>
      <Field label={b.shifts} wide><input value={f.shifts} onChange={e => set('shifts', e.target.value)} /></Field>
      <Field label={b.message} wide><textarea rows={4} value={f.message} onChange={e => set('message', e.target.value)} /></Field>
      <input className="lp-hp" tabIndex={-1} autoComplete="off" value={f.website} onChange={e => set('website', e.target.value)} aria-hidden="true" />
      <label className="lp-consent wide"><input type="checkbox" required checked={f.consent} onChange={e => set('consent', e.target.checked)} /> {t.consent}</label>
      {state.err && <div className="lp-err wide">{t.err}{uiText(state.err, lang)}</div>}
      <button className="lp-btn lp-btn-p wide" disabled={state.busy}>{state.busy ? '…' : b.submit}</button>
    </form>
  );
}

function ApplyForm({ t, job, clearJob }) {
  const { lang } = useLang();
  const j = t.jobs;
  const empty = { name: '', phone: '', email: '', nationality: '', languages: '', position: '', location: '', available_from: '', forklift: false, work_permit: '', experience: '', consent: false, website: '' };
  const [f, setF] = useState(empty);
  const [cv, setCv] = useState(null);
  const [state, setState] = useState({});
  const set = (k, v) => setF({ ...f, [k]: v });
  const submit = async (e) => {
    e.preventDefault();
    setState({ busy: true });
    try {
      const fd = new FormData();
      Object.entries(f).forEach(([k, v]) => fd.append(k, typeof v === 'boolean' ? String(v) : v));
      if (job) fd.append('job_id', job.id);
      if (cv) fd.append('cv', cv);
      await post('/api/v1/public/apply', fd, true);
      setState({ done: true }); setF(empty); setCv(null); clearJob();
    } catch (x) { setState({ err: x.message }); }
  };
  if (state.done) return <div className="lp-form lp-done">✓ {j.done}</div>;
  return (
    <form id="apply-form" className="lp-form" onSubmit={submit}>
      {job && <div className="lp-forjob wide">{j.forJob}: <b>{job.position}</b> {job.location && `· ${job.location}`} <button type="button" onClick={clearJob}>×</button></div>}
      <Field label={j.name}><input required minLength={2} value={f.name} onChange={e => set('name', e.target.value)} /></Field>
      <Field label={j.phone}><input required dir="ltr" type="tel" minLength={5} value={f.phone} onChange={e => set('phone', e.target.value)} /></Field>
      <Field label={j.email}><input dir="ltr" type="email" value={f.email} onChange={e => set('email', e.target.value)} /></Field>
      <Field label={j.nationality}><input value={f.nationality} onChange={e => set('nationality', e.target.value)} /></Field>
      <Field label={j.languages}><input value={f.languages} onChange={e => set('languages', e.target.value)} placeholder="DE, EN, PL…" /></Field>
      <Field label={j.position}><select value={f.position} onChange={e => set('position', e.target.value)}><option value="">—</option>{j.positions.map((p, i) => <option key={i} value={T.de.jobs.positions[i]}>{p}</option>)}</select></Field>
      <Field label={j.location}><input value={f.location} onChange={e => set('location', e.target.value)} /></Field>
      <Field label={j.available}><input type="date" value={f.available_from} onChange={e => set('available_from', e.target.value)} /></Field>
      <Field label={j.permit}><select value={f.work_permit} onChange={e => set('work_permit', e.target.value)}><option value="">—</option>{j.permits.map((p, i) => <option key={i} value={T.de.jobs.permits[i]}>{p}</option>)}</select></Field>
      <label className="lp-consent" style={{ alignSelf: 'end' }}><input type="checkbox" checked={f.forklift} onChange={e => set('forklift', e.target.checked)} /> {j.forklift}</label>
      <Field label={j.experience} wide><textarea rows={3} value={f.experience} onChange={e => set('experience', e.target.value)} /></Field>
      <Field label={j.cv} wide><input type="file" accept=".pdf,.png,.jpg,.jpeg,.heic,.webp,.doc,.docx" onChange={e => setCv(e.target.files[0] || null)} /></Field>
      <input className="lp-hp" tabIndex={-1} autoComplete="off" value={f.website} onChange={e => set('website', e.target.value)} aria-hidden="true" />
      <label className="lp-consent wide"><input type="checkbox" required checked={f.consent} onChange={e => set('consent', e.target.checked)} /> {t.consent}</label>
      {state.err && <div className="lp-err wide">{t.err}{uiText(state.err, lang)}</div>}
      <button className="lp-btn lp-btn-p wide" disabled={state.busy}>{state.busy ? '…' : j.submit}</button>
    </form>
  );
}
