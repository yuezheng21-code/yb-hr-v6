/**
 * Camera scanning that works on every phone: the browser's own BarcodeDetector where it exists
 * (Chrome / Android), otherwise ZXing in JavaScript (iPhone Safari, Firefox). Loaded only when a
 * camera is opened. Returns a stop() function.
 */
const FORMATS = ['qr_code', 'code_128', 'code_39', 'code_93', 'ean_13', 'ean_8', 'upc_a', 'upc_e', 'itf', 'codabar', 'data_matrix', 'pdf417', 'aztec'];

export const canUseCamera = () => typeof window !== 'undefined' && window.isSecureContext && !!navigator.mediaDevices?.getUserMedia;

export function scanFeedback() {
  try { navigator.vibrate?.(60); } catch { /* not supported */ }
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const o = ctx.createOscillator(); const g = ctx.createGain();
    o.frequency.value = 1200; g.gain.value = 0.08; o.connect(g); g.connect(ctx.destination);
    o.start(); o.stop(ctx.currentTime + 0.08); o.onended = () => ctx.close();
  } catch { /* audio blocked */ }
}

export async function startScanner(video, onCode) {
  const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
  video.srcObject = stream;
  video.setAttribute('playsinline', 'true');
  await video.play();
  let stopped = false, timer = null, reader = null;
  const stop = () => {
    stopped = true;
    if (timer) clearInterval(timer);
    try { reader?.reset(); } catch { /* already stopped */ }
    stream.getTracks().forEach(t => t.stop());
    video.srcObject = null;
  };
  let native = null;
  if ('BarcodeDetector' in window) {
    try {
      const have = typeof window.BarcodeDetector.getSupportedFormats === 'function' ? await window.BarcodeDetector.getSupportedFormats() : FORMATS;
      const formats = FORMATS.filter(f => have.includes(f));
      if (formats.length) native = new window.BarcodeDetector({ formats });
    } catch { native = null; }
  }
  if (native) {
    let busy = false;
    timer = setInterval(async () => {
      if (stopped || busy) return;
      busy = true;
      try {
        const value = (await native.detect(video))?.find(c => c.rawValue)?.rawValue?.trim();
        if (value && !stopped) onCode(value);
      } catch { /* unreadable frame */ } finally { busy = false; }
    }, 200);
    return stop;
  }
  const { BrowserMultiFormatReader } = await import('@zxing/library');
  reader = new BrowserMultiFormatReader(undefined, 250);
  reader.decodeFromStream(stream, video, (result) => {
    const value = result?.getText?.()?.trim();
    if (value && !stopped) onCode(value);
  }).catch(() => { /* stopped */ });
  return stop;
}
