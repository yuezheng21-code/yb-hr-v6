import { uiText as ui } from '../i18n/uiText.js';

const SRC = '/lrd/index.html';

/** 培训游戏 莱茵渡: the static game of frontend/public/lrd (a copy of repo ird-app/www, see docs/培训游戏接入.md) in a frame.
 *  It keeps its progress in the browser's own storage on this device; nothing is read from or written to HR data. */
export default function TrainingGame() {
  return (
    <div className="mz">
      <div className="mz-head">
        <div><div className="mz-title">{ui('培训游戏')}</div>
          <div className="mz-sub">{ui('入职培训、现场练习、管理岗测评和现场基础教材。进度只存在这台设备上，不计入人事记录。')}</div></div>
        <div className="mz-actions"><a className="mz-btn" href={SRC} target="_blank" rel="noopener noreferrer">{ui('全屏打开')}</a></div>
      </div>
      <iframe title={ui('培训游戏')} src={SRC} allow="fullscreen; autoplay"
        style={{ width: '100%', height: 'calc(100dvh - 190px)', minHeight: 560, border: '1px solid var(--bd)', borderRadius: 12, background: '#0e1013', display: 'block' }} />
    </div>
  );
}
