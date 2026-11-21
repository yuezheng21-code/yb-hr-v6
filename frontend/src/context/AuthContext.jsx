import { createContext, useContext, useEffect, useRef, useState } from 'react';
import { getToken, getUser, persistSession, clearSession } from '../services/auth.js';
import { useLang } from './LangContext.jsx';
import { setUiLanguage } from '../services/uiTranslate.js';
import { api } from '../services/api.js';
import { hasSavedLanguage, normalizeLanguage } from '../i18n/locale.js';

export const AuthCtx = createContext({ token: null, user: null, setAuth: () => {}, clearAuth: () => {} });

export function AuthProvider({ children }) {
  const { lang, setLang } = useLang();
  const [token, setToken] = useState(() => getToken());
  const [user, setUser] = useState(() => getUser());

  useEffect(() => {
    let cancelled = false;
    api('/api/v1/auth/refresh', { method: 'POST' })
      .then(({ access_token: restoredToken }) => api('/api/v1/auth/me', { token: restoredToken })
        .then(restoredUser => {
          if (cancelled) return;
          persistSession(restoredToken, restoredUser);
          setToken(restoredToken);
          setUser(restoredUser);
        }))
      .catch(() => {
        if (!cancelled) clearSession();
      });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => { setUiLanguage(lang, token).catch(() => {}); }, [lang, token]);

  // One language per person (owner, 2026-11-21: 手机语言、账号语言、系统消息语言一致): the account's language is what the
  // page shows and what system messages are written in. At sign-in a language picked on this device wins and is saved to
  // the account (the person just chose it); a device without a choice shows the account's. Picking another language
  // later saves it to the account at once.
  const looked = useRef(null);
  useEffect(() => {
    if (!token || !user) { looked.current = null; return; }
    const account = normalizeLanguage(user.lang, '');
    if (looked.current !== user.id) {
      looked.current = user.id;
      if (!hasSavedLanguage() && account && account !== lang) { setLang(account); return; }
    }
    if (lang === account) return;
    api('/api/v1/auth/me/lang', { method: 'PUT', token, body: { lang } })
      .then(({ lang: saved }) => { const next = { ...user, lang: saved }; persistSession(token, next); setUser(next); })
      .catch(() => {});
  }, [token, user?.id, user?.lang, lang]); // eslint-disable-line react-hooks/exhaustive-deps

  const setAuth = (tk, u) => { persistSession(tk, u); setToken(tk); setUser(u); };
  const clearAuth = () => { clearSession(); setToken(null); setUser(null); };

  return (
    <AuthCtx.Provider value={{ token, user, setAuth, clearAuth }}>
      {children}
    </AuthCtx.Provider>
  );
}

export function useAuth() {
  return useContext(AuthCtx);
}
