import { useLang } from '../context/LangContext.jsx';
import { uiText as ui } from '../i18n/uiText.js';
import { useEffect, useState } from 'react';
import { Download, Share, SquarePlus, X } from 'lucide-react';
import { canPrompt, isInstalled, isIos, onInstallChange, promptInstall } from '../services/install.js';

/** 「安装 App」: shown only where installing is possible and the app is not already installed. */
export default function InstallApp({ compact = false, className = '' }) {
  useLang();
  const [, tick] = useState(0);
  const [help, setHelp] = useState(false);
  useEffect(() => onInstallChange(() => tick(x => x + 1)), []);
  if (isInstalled() || (!canPrompt() && !isIos())) return null;
  const click = async () => { if (canPrompt()) await promptInstall(); else setHelp(true); };
  return <>
    <button type="button" className={`install-app${compact ? ' compact' : ''} ${className}`} onClick={click} title={ui("把神益实业安装到桌面 / 主屏幕")}>
      <Download size={compact ? 15 : 16} strokeWidth={1.7} />{!compact && ui('安装 App')}
    </button>
    {help && <div className="install-help" role="dialog" aria-modal="true" onClick={e => e.target === e.currentTarget && setHelp(false)}>
      <div className="install-sheet">
        <button type="button" className="install-x" onClick={() => setHelp(false)} aria-label={ui("关闭")}><X size={18} /></button>
        <b>{ui("安装到 iPhone / iPad 主屏幕")}</b>
        <ol>
          <li><Share size={16} /> {ui('在 Safari 中打开本页面，然后点击分享按钮。')}</li>
          <li><SquarePlus size={16} /> {ui('选择「添加到主屏幕」，再点击「添加」。')}</li>
        </ol>
        <p>{ui('之后可从主屏幕的应用图标打开神益实业。')}</p>
      </div>
    </div>}
  </>;
}
