import { createContext, useContext, useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import i18n, { RTL_LANGS, LANG_OPTIONS } from '../i18n/index.js';
import { activateLanguage, persistLanguage } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
import { brandCompanyName, brandSystemName } from '../brand.js';

const LangCtx = createContext(null);

export function LangProvider({ children }) {
  const [lang, setLangState] = useState(() => i18n.language);

  const setLang = (value) => {
    const l = activateLanguage(persistLanguage(value));
    setLangState(l);
    i18n.changeLanguage(l);
    document.documentElement.dir = RTL_LANGS.has(l) ? 'rtl' : 'ltr';
    document.documentElement.lang = l;
  };

  useEffect(() => {
    document.documentElement.dir = RTL_LANGS.has(lang) ? 'rtl' : 'ltr';
    document.documentElement.lang = lang;
    activateLanguage(lang);
    document.title = `${brandCompanyName(lang)} · ${brandSystemName(lang)}`;
    const meta = document.querySelector('meta[name="apple-mobile-web-app-title"]');
    if (meta) meta.content = brandCompanyName(lang);
    const manifest = document.querySelector('link[rel="manifest"]');
    if (manifest) manifest.href = `/manifest-${['zh','de','en','ar'].includes(lang) ? lang : 'en'}.webmanifest`;
  }, [lang]);

  return (
    <LangCtx.Provider value={{ lang, setLang }}>
      {children}
    </LangCtx.Provider>
  );
}

export function useLang() {
  const { t } = useTranslation();
  const ctx = useContext(LangCtx);
  if (!ctx) throw new Error('useLang must be used within LangProvider');
  return { t, ui: (source, values) => uiText(source, ctx.lang, values), lang: ctx.lang, setLang: ctx.setLang };
}

export function LangSwitcher() {
  const { lang, setLang } = useContext(LangCtx);
  return (
    <select aria-label={uiText('语言', lang)} className="fsl lang-sw" value={lang} onChange={e => setLang(e.target.value)}>
      {LANG_OPTIONS.map(([code, label]) => (
        <option key={code} value={code}>{label}</option>
      ))}
    </select>
  );
}
