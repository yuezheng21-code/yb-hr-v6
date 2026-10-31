import { useEffect, useState } from 'react';
import { Download, Share, SquarePlus, X } from 'lucide-react';
import { canPrompt, isInstalled, isIos, onInstallChange, promptInstall } from '../services/install.js';

/** 「安装 App」: shown only where installing is possible and the app is not already installed. */
export default function InstallApp({ compact = false, className = '' }) {
  const [, tick] = useState(0);
  const [help, setHelp] = useState(false);
  useEffect(() => onInstallChange(() => tick(x => x + 1)), []);
  if (isInstalled() || (!canPrompt() && !isIos())) return null;
  const click = async () => { if (canPrompt()) await promptInstall(); else setHelp(true); };
  return <>
    <button type="button" className={`install-app${compact ? ' compact' : ''} ${className}`} onClick={click} title="把神益工作台安装到桌面 / 主屏幕">
      <Download size={compact ? 15 : 16} strokeWidth={1.7} />{!compact && ' 安装 App'}
    </button>
    {help && <div className="install-help" role="dialog" aria-modal="true" onClick={e => e.target === e.currentTarget && setHelp(false)}>
      <div className="install-sheet">
        <button type="button" className="install-x" onClick={() => setHelp(false)} aria-label="关闭"><X size={18} /></button>
        <b>安装到 iPhone / iPad 主屏幕</b>
        <ol>
          <li>用 <b>Safari</b> 打开本页面，点底部的 <Share size={16} /> 分享按钮</li>
          <li>往下滑，点 <SquarePlus size={16} /> <b>添加到主屏幕</b>，再点「添加」</li>
        </ol>
        <p>之后从主屏幕的「神益工作台」图标打开，就像普通 App 一样全屏使用，登录状态会保留。</p>
      </div>
    </div>}
  </>;
}
