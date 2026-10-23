import { useState, useEffect } from 'react';
import { useLang } from '../context/LangContext.jsx';
import { brandMotto, brandSystemName, brandCompanyName, brandShortName } from '../brand.js';
import '../styles/landing.css';

/*
 * Public website: concise company services, separate company/candidate entry points,
 * business inquiry → leads, job application → talent pool, and the login entry. No auth required.
 */

const T = {
  de: {
    nav: { services: 'Leistungen', approach: 'Ablauf', business: 'Unternehmen', jobs: 'Bewerber', login: 'Systemzugang' },
    hero: {
      kicker: 'Personaldienstleistung · Lagerlogistik · Onsite-Management',
      title: 'Das passende Team für Ihren Lagerbetrieb.',
      sub: 'Personal und operative Unterstützung für E-Commerce, Lager und Containerabwicklung – flexibel nach Bedarf und klar organisiert.',
      cta1: 'Unternehmen anfragen', cta2: 'Stellen ansehen', cta3: 'Eigenständiges WMS',
    },
    audience: {
      title: 'Was suchen Sie?',
      company: 'Personal, klar abgegrenzte Lagerleistungen oder operative Unterstützung direkt am Standort.',
      candidate: 'Aktuelle Einsätze in Lager, Kommissionierung, Staplerbetrieb und Containerhandling.',
    },
    services: {
      title: 'Leistungen',
      sub: 'Einzeln oder kombiniert – passend zu Aufgabe, Volumen und Saison.',
      items: [
        ['Personalüberlassung', 'Flexible Kapazität über zugelassene Partner nach AÜG – mit klaren Zuständigkeiten.'],
        ['Lager & E-Commerce', 'Wareneingang, Kommissionierung, Verpackung, FBA-Vorbereitung und Retouren.'],
        ['Containerhandling', 'Entladung, Sortierung, Palettierung und Verladung von 20′/40′/45′-Containern.'],
        ['Werk-/Dienstleistungen & Onsite', 'Abgegrenzte Prozessmodule mit Einsatzplanung, Teamkoordination und Qualitätsnachweis.'],
      ],
    },
    approach: {
      title: 'So arbeiten wir',
      lead: 'Ein klarer Rahmen vor dem Einsatz. Nachvollziehbare Leistung im laufenden Betrieb.',
      steps: [
        ['01', 'Bedarf klären', 'Aufgabe, Standort, Volumen und Zeitraum gemeinsam festlegen.'],
        ['02', 'Team & Ablauf planen', 'Qualifikationen, Schichten und Verantwortlichkeiten abstimmen.'],
        ['03', 'Leistung nachweisen', 'Mengen, Zeiten und Abweichungen nachvollziehbar dokumentieren.'],
      ],
      compliance: 'AÜG-Überlassung und Werk-/Dienstleistungen werden nach tatsächlicher Tätigkeit und Weisungsstruktur getrennt ausgestaltet.',
    },
    business: {
      title: 'Für Unternehmen', sub: 'Beschreiben Sie kurz Standort und Bedarf. Wir melden uns in der Regel innerhalb eines Werktags.',
      company: 'Firma *', contact: 'Ansprechpartner *', email: 'E-Mail *', phone: 'Telefon', location: 'Standort / Lager',
      services: 'Benötigte Leistungen', headcount: 'Personalbedarf (ca.)', volume: 'Volumen (z. B. 15 Container/Woche)',
      start: 'Start ab', duration: 'Dauer', durations: ['Kurzfristig / Saison', 'Bis 6 Monate', 'Langfristig'], shifts: 'Schichten (z. B. Früh/Spät, Wochenende)',
      message: 'Weitere Informationen', submit: 'Anfrage senden', done: 'Vielen Dank! Ihre Anfrage ist eingegangen. Referenz: ',
    },
    svc: { amazon: 'Amazon / FBA', temu: 'TEMU / E-Commerce', container: 'Container Be-/Entladung', warehouse: 'Lagerprozesse', project: 'Projekt / Werkvertrag', leasing: 'Personalüberlassung', operations: 'Betriebsführung vor Ort' },
    jobs: {
      title: 'Karriere', sub: 'Lager, Kommissionierung, Stapler, Container und Teamleitung – aktuelle Einsätze und Bewerbung hier.',
      open: 'Offene Stellen', none: 'Aktuell keine ausgeschriebenen Stellen – Initiativbewerbungen sind jederzeit willkommen.',
      apply: 'Bewerben', people: 'Personen', from: 'ab',
      name: 'Vor- und Nachname *', phone: 'Telefon / WhatsApp *', email: 'E-Mail', nationality: 'Staatsangehörigkeit', languages: 'Sprachen',
      position: 'Gewünschte Tätigkeit', positions: ['Lagerhelfer', 'Kommissionierer', 'Staplerfahrer', 'Container-Entlader', 'Teamleiter'],
      location: 'Bevorzugter Ort', available: 'Verfügbar ab', forklift: 'Ich habe einen Staplerschein',
      permit: 'Arbeitserlaubnis', permits: ['EU-Bürger/in', 'Aufenthaltstitel mit Arbeitserlaubnis', 'Benötige Unterstützung'],
      experience: 'Erfahrung (kurz)', cv: 'Lebenslauf (PDF, Foto oder Word, max. 15 MB)', submit: 'Bewerbung senden', forJob: 'Bewerbung für',
      done: 'Vielen Dank für Ihre Bewerbung! Wir melden uns telefonisch oder per WhatsApp.',
    },
    consent: 'Ich stimme der Verarbeitung meiner Angaben zur Bearbeitung meiner Anfrage zu (DSGVO). *',
    footer: { contact: 'Kontakt', staff: 'Systemzugang', imprint: 'Impressum', privacy: 'Datenschutz', rights: 'Alle Rechte vorbehalten.' },
    err: 'Senden fehlgeschlagen: ',
    wmsMissing: 'Die eigenständige WMS-Adresse ist noch nicht konfiguriert.',
    wmsInvalid: 'Die konfigurierte WMS-Adresse ist ungültig; HTTPS ist erforderlich.',
  },
  zh: {
    nav: { services: '服务范围', approach: '合作流程', business: '企业客户', jobs: '求职者', login: '系统登录' },
    hero: {
      kicker: '仓储运营 · 人力服务 · 驻场管理',
      title: '为仓库运营匹配合适的人与团队。',
      sub: '面向电商仓、物流仓和装卸柜项目，提供派遣、项目承接及驻场运营支持。',
      cta1: '企业需求咨询', cta2: '查看岗位', cta3: 'WMS 仓储系统',
    },
    audience: {
      title: '您是企业客户，还是求职者？',
      company: '需要弹性人力、边界清晰的仓库作业，或驻场运营支持。',
      candidate: '查看仓库操作、拣货、叉车、卸柜等岗位，并直接提交申请。',
    },
    services: {
      title: '服务范围',
      sub: '可单独或组合使用，按任务、业务量和旺季需求安排。',
      items: [
        ['人员派遣（AÜG）', '通过合规合作方补充日常或旺季人力，明确雇主与现场指挥关系。'],
        ['电商与仓内作业', '收货、拣货、打包、FBA 备货和退货处理。'],
        ['装卸柜与货物处理', '20/40/45 尺柜卸货、分拣、打托和装车。'],
        ['项目承接与驻场管理', '承接边界清晰的作业模块，负责排班、现场协调和质量记录。'],
      ],
    },
    approach: {
      title: '合作流程',
      lead: '进场前明确范围，作业中记录结果。',
      steps: [
        ['01', '明确需求', '共同确认任务、仓库地点、业务量和周期。'],
        ['02', '安排团队与流程', '确认技能、班次和现场责任人。'],
        ['03', '记录并核对结果', '记录件量、工时和异常，支持后续核对。'],
      ],
      compliance: '根据实际工作内容和指挥关系，分别确定 AÜG 派遣或 Werk-/Dienstvertrag 模式。',
    },
    business: {
      title: '企业合作', sub: '简单说明仓库地点和用工需求，我们通常会在一个工作日内联系。',
      company: '公司名称 *', contact: '联系人 *', email: '邮箱 *', phone: '电话', location: '仓库地点',
      services: '需要的服务', headcount: '预计人数', volume: '业务量（如每周 15 个柜）',
      start: '期望开始', duration: '合作期限', durations: ['短期 / 旺季', '6 个月以内', '长期'], shifts: '班次（早/晚班、周末等）',
      message: '补充说明', submit: '提交需求', done: '提交成功！我们会尽快与您联系。编号：',
    },
    svc: { amazon: 'Amazon / FBA', temu: 'TEMU / 跨境电商', container: '装卸柜', warehouse: '仓内作业', project: '项目承包', leasing: '人员派遣', operations: '驻场运营管理' },
    jobs: {
      title: '加入我们', sub: '仓库操作、拣货、叉车、卸柜和班组岗位，可查看当前岗位并直接申请。',
      open: '在招岗位', none: '暂无公开岗位，欢迎直接投递简历。', apply: '投递', people: '人', from: '起',
      name: '姓名 *', phone: '电话 / WhatsApp *', email: '邮箱', nationality: '国籍', languages: '语言',
      position: '意向岗位', positions: ['仓库操作员', '拣货员', '叉车司机', '卸柜工', '班组长'],
      location: '期望工作地点', available: '可到岗日期', forklift: '我有叉车证（Staplerschein）',
      permit: '工作许可', permits: ['欧盟公民', '持工作许可的居留', '需要协助办理'],
      experience: '工作经验（简述）', cv: '简历（PDF、照片或 Word，最大 15 MB）', submit: '提交申请', forJob: '应聘',
      done: '感谢投递！我们会通过电话或 WhatsApp 联系您。',
    },
    consent: '我同意贵公司为处理本次申请而使用我提交的信息（GDPR）。*',
    footer: { contact: '联系方式', staff: '系统登录', imprint: '法律声明', privacy: '隐私政策', rights: '版权所有。' },
    err: '提交失败：',
    wmsMissing: '独立 WMS 地址尚未配置。',
    wmsInvalid: 'WMS 地址无效；正式环境必须使用 HTTPS。',
  },
  en: {
    nav: { services: 'Services', approach: 'How it works', business: 'Companies', jobs: 'Candidates', login: 'System login' },
    hero: {
      kicker: 'Staffing · Warehouse operations · On-site management',
      title: 'The right team for your warehouse operation.',
      sub: 'Flexible staffing and operational support for e-commerce, warehouse and container work.',
      cta1: 'Talk to our team', cta2: 'View jobs', cta3: 'WMS warehouse system',
    },
    audience: {
      title: 'What are you looking for?',
      company: 'Staffing, clearly scoped warehouse services or operational support on site.',
      candidate: 'Explore warehouse, picking, forklift and container roles and apply directly.',
    },
    services: {
      title: 'Services',
      sub: 'Use one service or combine them to match your task, volume and season.',
      items: [
        ['Staff leasing (AÜG)', 'Flexible capacity through authorised partners, with clear employer and instruction roles.'],
        ['E-commerce & warehouse', 'Receiving, picking, packing, FBA preparation and returns.'],
        ['Container handling', 'Unloading, sorting, palletising and loading 20/40/45 ft containers.'],
        ['Contracted modules & onsite', 'Clearly scoped process modules with workforce planning, team coordination and quality records.'],
      ],
    },
    approach: {
      title: 'How we work',
      lead: 'Agree the scope before the assignment. Track delivery as work progresses.',
      steps: [
        ['01', 'Understand the need', 'Agree the task, location, volume and timeframe.'],
        ['02', 'Plan the team and workflow', 'Confirm qualifications, shifts and on-site responsibilities.'],
        ['03', 'Record the result', 'Track quantities, hours and exceptions for clear follow-up.'],
      ],
      compliance: 'Staff leasing and contracted services are scoped separately according to the actual work and instruction structure.',
    },
    business: {
      title: 'For companies', sub: 'Tell us about your site and requirements. We usually reply within one business day.',
      company: 'Company *', contact: 'Contact person *', email: 'Email *', phone: 'Phone', location: 'Location / warehouse',
      services: 'Services needed', headcount: 'Headcount (approx.)', volume: 'Volume (e.g. 15 containers/week)',
      start: 'Start from', duration: 'Duration', durations: ['Short-term / season', 'Up to 6 months', 'Long-term'], shifts: 'Shifts (e.g. early/late, weekends)',
      message: 'Further details', submit: 'Send inquiry', done: 'Thank you! We received your inquiry. Reference: ',
    },
    svc: { amazon: 'Amazon / FBA', temu: 'TEMU / e-commerce', container: 'Container handling', warehouse: 'Warehouse processes', project: 'Project / contract work', leasing: 'Staff leasing', operations: 'On-site management' },
    jobs: {
      title: 'Careers', sub: 'Warehouse, picking, forklift, container and team-lead roles. See current openings and apply here.',
      open: 'Open positions', none: 'No open positions listed right now – speculative applications are always welcome.', apply: 'Apply', people: 'people', from: 'from',
      name: 'Full name *', phone: 'Phone / WhatsApp *', email: 'Email', nationality: 'Nationality', languages: 'Languages',
      position: 'Preferred role', positions: ['Warehouse operative', 'Picker', 'Forklift driver', 'Container unloader', 'Team lead'],
      location: 'Preferred location', available: 'Available from', forklift: 'I have a forklift licence',
      permit: 'Work permit', permits: ['EU citizen', 'Residence permit with work authorisation', 'Need support'],
      experience: 'Experience (short)', cv: 'CV (PDF, photo or Word, max. 15 MB)', submit: 'Send application', forJob: 'Applying for',
      done: 'Thank you for applying! We will contact you by phone or WhatsApp.',
    },
    consent: 'I agree to the processing of my details to handle my request (GDPR). *',
    footer: { contact: 'Contact', staff: 'System access', imprint: 'Imprint', privacy: 'Privacy', rights: 'All rights reserved.' },
    err: 'Sending failed: ',
    wmsMissing: 'The standalone WMS address is not configured yet.',
    wmsInvalid: 'The WMS address is invalid; HTTPS is required.',
  },
};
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
  const L = lang === 'zh' ? 'zh' : lang === 'de' ? 'de' : 'en';
  const motto = brandMotto(lang);
  const systemName = brandSystemName(lang);
  const t = T[L];
  const [info, setInfo] = useState(null);
  const [menu, setMenu] = useState(false);
  const [job, setJob] = useState(null);
  const [wmsHint, setWmsHint] = useState('');
  const openWms = () => {
    const configured = import.meta.env.VITE_WMS_URL?.trim();
    if (!configured) { setWmsHint(t.wmsMissing); return; }
    try {
      const target = new URL(configured);
      if (target.protocol !== 'https:' && !(target.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(target.hostname))) throw new Error('invalid');
      window.open(target.href, '_blank', 'noopener,noreferrer');
      setWmsHint('');
    } catch { setWmsHint(t.wmsInvalid); }
  };

  useEffect(() => { fetch('/api/v1/public/info').then(r => (r.ok ? r.json() : null)).then(setInfo).catch(() => {}); }, []);
  useEffect(() => { document.title = `${brandCompanyName(lang)} · ${systemName}`; }, [systemName]);

  const go = (id) => { setMenu(false); document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' }); };
  const c = info?.company || {};
  const name = brandShortName(lang);

  return (
    <div className="lp">
      <header className="lp-nav">
        <div className="lp-wrap lp-nav-in">
          <button className="lp-brand" onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })}>
            <span className="lp-logo"><img src="/shenyi-mark.svg" alt="" /></span><span className="lp-brand-copy"><strong>{name}</strong><small>{motto}</small></span>
          </button>
          <nav className={`lp-links ${menu ? 'open' : ''}`}>
            {['services', 'approach', 'business', 'jobs'].map(k => <button key={k} onClick={() => go(k)}>{t.nav[k]}</button>)}
          </nav>
          <div className="lp-nav-r">
            <select className="lp-lang" value={L} onChange={e => setLang(e.target.value)} aria-label="Language">
              <option value="de">DE</option><option value="en">EN</option><option value="zh">中文</option>
            </select>
            <button className="lp-btn lp-btn-s" onClick={onLogin}>{t.nav.login}</button>
            <button className="lp-burger" aria-label="Menu" onClick={() => setMenu(!menu)}>☰</button>
          </div>
        </div>
      </header>

      <section className="lp-hero">
        <div className="lp-wrap">
          <div className="lp-hero-sticker" aria-hidden="true">
            <svg viewBox="0 0 220 190" role="presentation">
              <ellipse cx="112" cy="171" rx="78" ry="10" fill="#263b49" opacity=".13" />
              <rect x="22" y="126" width="46" height="40" rx="8" fill="#e8a244" stroke="#293d4a" strokeWidth="3" />
              <path d="M44 127v38M24 141h42" fill="none" stroke="#fff5df" strokeWidth="4" />
              <rect x="157" y="132" width="37" height="34" rx="7" fill="#d88935" stroke="#293d4a" strokeWidth="3" />
              <path d="M175 133v32M159 145h33" fill="none" stroke="#fff5df" strokeWidth="3" />
              <rect x="77" y="105" width="72" height="64" rx="22" fill="#365262" stroke="#293d4a" strokeWidth="4" />
              <path d="M91 115l22 10 22-10 13 48H79z" fill="#f1b553" stroke="#293d4a" strokeWidth="3" strokeLinejoin="round" />
              <path d="M93 141h40M96 151h34" stroke="#fff5df" strokeWidth="5" strokeLinecap="round" />
              <rect x="83" y="46" width="62" height="75" rx="27" fill="#fff9ed" stroke="#293d4a" strokeWidth="4" />
              <path d="M83 64c1-26 14-41 31-41s30 15 31 41" fill="#f1b553" stroke="#293d4a" strokeWidth="4" />
              <path d="M74 63c20-8 72-8 91 0l-4 13c-26-6-57-6-83 0z" fill="#e69b3a" stroke="#293d4a" strokeWidth="4" strokeLinejoin="round" />
              <circle cx="101" cy="88" r="3.6" fill="#293d4a" />
              <circle cx="128" cy="88" r="3.6" fill="#293d4a" />
              <path d="M104 100q10 10 21 0" fill="none" stroke="#293d4a" strokeWidth="3.5" strokeLinecap="round" />
              <circle cx="92" cy="98" r="5" fill="#efb2a1" opacity=".75" />
              <circle cx="138" cy="98" r="5" fill="#efb2a1" opacity=".75" />
              <path d="M151 120l14-8 9 14-14 8z" fill="#fff9ed" stroke="#293d4a" strokeWidth="3" />
            </svg>
            <span>WAREHOUSE TEAM</span>
          </div>
          <div className="lp-kicker">{t.hero.kicker}</div>
          <div className="lp-motto">{motto}</div>
          <h1>{t.hero.title}</h1>
          <p>{t.hero.sub}</p>
          <div className="lp-cta">
            <button className="lp-btn lp-btn-p" onClick={() => go('business')}>{t.hero.cta1}</button>
            <button className="lp-btn" onClick={() => go('jobs')}>{t.hero.cta2}</button>
            <button className="lp-btn lp-btn-p" onClick={openWms}>{t.hero.cta3} ↗</button>
          </div>
          {wmsHint && <p className="lp-muted" role="status" style={{ marginTop: 12 }}>{wmsHint}</p>}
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
            <button onClick={onLogin}>{t.footer.staff}</button>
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
      setState({ done: b.done + (r.ref || '') }); setF(empty);
    } catch (x) { setState({ err: t.err + x.message }); }
  };
  if (state.done) return <div className="lp-form lp-done">✓ {state.done}</div>;
  return (
    <form className="lp-form" onSubmit={submit}>
      <Field label={b.company}><input required minLength={2} value={f.company} onChange={e => set('company', e.target.value)} /></Field>
      <Field label={b.contact}><input required minLength={2} value={f.contact_name} onChange={e => set('contact_name', e.target.value)} /></Field>
      <Field label={b.email}><input required type="email" value={f.email} onChange={e => set('email', e.target.value)} /></Field>
      <Field label={b.phone}><input type="tel" value={f.phone} onChange={e => set('phone', e.target.value)} /></Field>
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
      <Field label={b.duration}><select value={f.duration} onChange={e => set('duration', e.target.value)}><option value="">—</option>{b.durations.map(d => <option key={d}>{d}</option>)}</select></Field>
      <Field label={b.shifts} wide><input value={f.shifts} onChange={e => set('shifts', e.target.value)} /></Field>
      <Field label={b.message} wide><textarea rows={4} value={f.message} onChange={e => set('message', e.target.value)} /></Field>
      <input className="lp-hp" tabIndex={-1} autoComplete="off" value={f.website} onChange={e => set('website', e.target.value)} aria-hidden="true" />
      <label className="lp-consent wide"><input type="checkbox" required checked={f.consent} onChange={e => set('consent', e.target.checked)} /> {t.consent}</label>
      {state.err && <div className="lp-err wide">{state.err}</div>}
      <button className="lp-btn lp-btn-p wide" disabled={state.busy}>{state.busy ? '…' : b.submit}</button>
    </form>
  );
}

function ApplyForm({ t, job, clearJob }) {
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
    } catch (x) { setState({ err: t.err + x.message }); }
  };
  if (state.done) return <div className="lp-form lp-done">✓ {j.done}</div>;
  return (
    <form id="apply-form" className="lp-form" onSubmit={submit}>
      {job && <div className="lp-forjob wide">{j.forJob}: <b>{job.position}</b> {job.location && `· ${job.location}`} <button type="button" onClick={clearJob}>×</button></div>}
      <Field label={j.name}><input required minLength={2} value={f.name} onChange={e => set('name', e.target.value)} /></Field>
      <Field label={j.phone}><input required type="tel" minLength={5} value={f.phone} onChange={e => set('phone', e.target.value)} /></Field>
      <Field label={j.email}><input type="email" value={f.email} onChange={e => set('email', e.target.value)} /></Field>
      <Field label={j.nationality}><input value={f.nationality} onChange={e => set('nationality', e.target.value)} /></Field>
      <Field label={j.languages}><input value={f.languages} onChange={e => set('languages', e.target.value)} placeholder="DE, EN, PL…" /></Field>
      <Field label={j.position}><select value={f.position} onChange={e => set('position', e.target.value)}><option value="">—</option>{j.positions.map(p => <option key={p}>{p}</option>)}</select></Field>
      <Field label={j.location}><input value={f.location} onChange={e => set('location', e.target.value)} /></Field>
      <Field label={j.available}><input type="date" value={f.available_from} onChange={e => set('available_from', e.target.value)} /></Field>
      <Field label={j.permit}><select value={f.work_permit} onChange={e => set('work_permit', e.target.value)}><option value="">—</option>{j.permits.map(p => <option key={p}>{p}</option>)}</select></Field>
      <label className="lp-consent" style={{ alignSelf: 'end' }}><input type="checkbox" checked={f.forklift} onChange={e => set('forklift', e.target.checked)} /> {j.forklift}</label>
      <Field label={j.experience} wide><textarea rows={3} value={f.experience} onChange={e => set('experience', e.target.value)} /></Field>
      <Field label={j.cv} wide><input type="file" accept=".pdf,.png,.jpg,.jpeg,.heic,.webp,.doc,.docx" onChange={e => setCv(e.target.files[0] || null)} /></Field>
      <input className="lp-hp" tabIndex={-1} autoComplete="off" value={f.website} onChange={e => set('website', e.target.value)} aria-hidden="true" />
      <label className="lp-consent wide"><input type="checkbox" required checked={f.consent} onChange={e => set('consent', e.target.checked)} /> {t.consent}</label>
      {state.err && <div className="lp-err wide">{state.err}</div>}
      <button className="lp-btn lp-btn-p wide" disabled={state.busy}>{state.busy ? '…' : j.submit}</button>
    </form>
  );
}
