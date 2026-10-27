import { useEffect, useRef, useState } from 'react';
import { Camera, X } from 'lucide-react';

const FALLBACK_FORMATS = [
  'qr_code', 'code_128', 'code_39', 'code_93', 'ean_13', 'ean_8',
  'upc_a', 'upc_e', 'itf', 'codabar', 'data_matrix', 'pdf417', 'aztec',
];

export default function CameraScanButton({ onScan, title = '扫码输入' }) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState('camera');
  const [status, setStatus] = useState('正在准备摄像头…');
  const [manualValue, setManualValue] = useState('');
  const videoRef = useRef(null);
  const scanHandler = useRef(onScan);
  scanHandler.current = onScan;

  useEffect(() => {
    if (!open) return undefined;
    let stopped = false;
    let timer = null;
    let stream = null;
    let detecting = false;
    const stop = () => {
      if (timer) window.clearInterval(timer);
      timer = null;
      stream?.getTracks().forEach(track => track.stop());
      stream = null;
      if (videoRef.current) videoRef.current.srcObject = null;
    };
    const start = async () => {
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !('BarcodeDetector' in window)) {
        setMode('manual');
        setStatus('此浏览器不支持摄像头扫码；可用手持扫描枪扫描，或在下方输入扫描结果。');
        return;
      }
      try {
        const available = typeof window.BarcodeDetector.getSupportedFormats === 'function'
          ? await window.BarcodeDetector.getSupportedFormats()
          : FALLBACK_FORMATS;
        const formats = FALLBACK_FORMATS.filter(format => available.includes(format));
        if (!formats.length) {
          setMode('manual');
          setStatus('此浏览器没有可用的条码格式；可用手持扫描枪或手动输入。');
          return;
        }
        const detector = new window.BarcodeDetector({ formats });
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
        if (stopped) { stream.getTracks().forEach(track => track.stop()); return; }
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          await videoRef.current.play();
        }
        setMode('camera');
        setStatus('将条码或二维码放入画面中央，识别后自动填入。');
        timer = window.setInterval(async () => {
          if (stopped || detecting || !videoRef.current) return;
          detecting = true;
          try {
            const codes = await detector.detect(videoRef.current);
            const value = codes?.find(code => code.rawValue)?.rawValue?.trim();
            if (value && !stopped) {
              stopped = true;
              stop();
              scanHandler.current?.(value);
              setOpen(false);
            }
          } catch (_) {
            // Camera frames can be temporarily unreadable; keep scanning.
          } finally {
            detecting = false;
          }
        }, 250);
      } catch (error) {
        setMode('manual');
        setStatus(error?.name === 'NotAllowedError'
          ? '摄像头权限未开启；允许摄像头访问后重试，或使用手持扫描枪/手动输入。'
          : '无法启动摄像头；请检查设备权限，或使用手持扫描枪/手动输入。');
        stop();
      }
    };
    start();
    return () => { stopped = true; stop(); };
  }, [open]);

  const submitManual = event => {
    event.preventDefault();
    const value = manualValue.trim();
    if (!value) return;
    scanHandler.current?.(value);
    setManualValue('');
    setOpen(false);
  };

  return <>
    <button type="button" className="b bgs" onClick={() => { setManualValue(''); setOpen(true); }} aria-label={title} title={title}
      style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 6, whiteSpace: 'nowrap', minHeight: 40 }}>
      <Camera size={15} /> 扫码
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
          : <form onSubmit={submitManual} style={{ display: 'flex', gap: 8 }}>
              <input className="fi" autoFocus autoComplete="off" value={manualValue} onChange={event => setManualValue(event.target.value)}
                onKeyDown={event => { if (event.key === 'Enter') submitManual(event); }} placeholder="用手持扫描枪扫描，或输入编码" />
              <button type="submit" className="b bga" disabled={!manualValue.trim()}>确认</button>
            </form>}
      </div>
    </div>}
  </>;
}
