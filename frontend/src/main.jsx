import React from 'react';
import './services/install.js';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
// the fonts come from our own server (a font service would get every visitor's address)
import '@fontsource-variable/outfit';
import '@fontsource-variable/noto-sans-sc';
import '@fontsource-variable/noto-sans-arabic';
import './styles/theme.css';
import './styles/minimal.css';
import './styles/shenyi.css';
import './styles/localization.css';
import './i18n/index.js';
import { LangProvider } from './context/LangContext.jsx';
import { ToastProvider } from './context/ToastContext.jsx';
import { AuthProvider } from './context/AuthContext.jsx';
import App from './App.jsx';

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <BrowserRouter>
      <LangProvider>
        <AuthProvider>
          <ToastProvider>
            <App />
          </ToastProvider>
        </AuthProvider>
      </LangProvider>
    </BrowserRouter>
  </React.StrictMode>
);
