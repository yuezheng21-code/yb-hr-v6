import { useEffect, useRef, useState } from 'react';
import { Camera, X } from 'lucide-react';
import { canUseCamera, scanFeedback, startScanner } from '../services/scanner.js';

export default function CameraScanButton({ onScan, title = '扫码输入', label = '扫码', continuous = false, big = false }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState('camera');
  const [status, setStatus] = useState('正在准备摄像头…');
  const [manualValue, setManualValue] = useState('');
  const [manualPick, setManualPick] = useState(false);
  const videoRef = useRef(null);
  const scanHandler = useRef(onScan);
  scanHandler.current = onScan;
  const continuousRef = useRef(continuous);
  continuousRef.current = continuous;

  useEffect(() => {
    if (!open) return undefined;
    if (manualPick) { setMode('manual'); setStatus('用手持扫描枪扫描，或手动输入。'); return undefined; }
    let stopped = false;
    let stop = () => {};
    let last = '', lastAt = 0;
    const start = async () => {
      if (!canUseCamera()) {
        setMode('manual');
        setStatus('此页面无法使用摄像头（需要 https）；可用手持扫描枪扫描，或在下方输入。');
        return;
      }
      try {
        setMode('camera');
        setStatus('将条码或二维码放入画面中央，识别后自动填入。');
        await new Promise(r => requestAnimationFrame(r));
        if (stopped || !videoRef.current) return;
        stop = await startScanner(videoRef.current, value => {
          if (stopped || (value === last && Date.now() - lastAt < 2500)) return;
          last = value; lastAt = Date.now();
          scanFeedback();
          if (continuousRef.current) { scanHandler.current?.(value); setStatus(`已扫：${value}，可继续扫下一个`); return; }
          stopped = true; stop(); scanHandler.current?.(value); setOpen(false);
        });
        if (stopped) stop();
      } catch (error) {
        setMode('manual');
        setStatus(error?.name === 'NotAllowedError'
          ? '摄像头权限未开启；在浏览器设置里允许摄像头后重试，或用扫描枪 / 手动输入。'
          : '无法启动摄像头；请检查设备权限，或用扫描枪 / 手动输入。');
      }
    };
    start();
    return () => { stopped = true; stop(); };
  }, [open, manualPick]);

  const submitManual = event => {
    event.preventDefault();
    const value = manualValue.trim();
    if (!value) return;
    scanHandler.current?.(value);
    setManualValue('');
    if (!continuousRef.current) setOpen(false);
  };

  return <>
    <button type="button" className="b bgs" onClick={() => { setManualValue(''); setManualPick(false); setOpen(true); }} aria-label={title} title={title}
      style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 6, whiteSpace: 'nowrap', minHeight: big ? 56 : 40, fontSize: big ? 16 : undefined, padding: big ? '0 20px' : undefined }}>
      <Camera size={big ? 20 : 15} /> {label}
    </button>
    {open && <div role="dialog" aria-modal="true" aria-label={title}
      style={{ position: 'fixed', inset: 0, zIndex: 10000, background: 'rgba(8,18,31,.78)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16 }}>
      <div style={{ width: 'min(520px, 100%)', background: 'var(--bg, #fff)', color: 'var(--tx, #172c45)', borderRadius: 14, padding: 16, boxShadow: '0 20px 70px #0006' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, marginBottom: 8 }}>
          <strong>{title}</strong>
          <button type="button" className="b bgs" onClick={() => setOpen(false)} aria-label="关闭扫码窗口" style={{ minHeight: 36, padding: '6px 10px' }}><X size={16} /></button>
        </div>
        <p className="tm" style={{ fontSize: 12, margin: '4px 0 10px' }}>{status}</p>
        {mode === 'camera'
          ? <video ref={videoRef} muted playsInline autoPlay style={{ display: 'block', width: '100%', maxHeight: '55vh', objectFit: 'cover', borderRadius: 10, background: '#111' }} />
          : null}
        {mode === 'camera' && <div className="tm" style={{ fontSize: 11, marginTop: 8 }}>扫不出来？<button type="button" className="b bgs" style={{ minHeight: 28, padding: '2px 8px', fontSize: 11 }} onClick={() => setManualPick(true)}>手动输入</button></div>}
        {mode === 'manual'
          ? <form onSubmit={submitManual} style={{ display: 'flex', gap: 8 }}>
              <input className="fi" autoFocus autoComplete="off" value={manualValue} onChange={event => setManualValue(event.target.value)}
                onKeyDown={event => { if (event.key === 'Enter') submitManual(event); }} placeholder="用手持扫描枪扫描，或输入编码" />
              <button type="submit" className="b bga" disabled={!manualValue.trim()}>确认</button>
            </form> : null}
      </div>
    </div>}
  </>;
}
