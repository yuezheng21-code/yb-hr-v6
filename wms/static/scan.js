/* Camera scanning for every scan field (PDA, console, OMS). A scanner gun keeps working as before;
   on a phone or tablet each scan field gets a camera button. The browser's own BarcodeDetector is
   used where it exists, otherwise ZXing (vendor/zxing.min.js, loaded only when the camera opens).
   A scanned value is typed into the field and Enter is pressed, so every existing handler runs. */
(function () {
  const FORMATS = ['qr_code', 'code_128', 'code_39', 'code_93', 'ean_13', 'ean_8', 'upc_a', 'upc_e', 'itf', 'codabar', 'data_matrix', 'pdf417', 'aztec'];
  let zxing = null;
  const loadZxing = () => zxing || (zxing = new Promise((ok, bad) => {
    const s = document.createElement('script'); s.src = '/static/vendor/zxing.min.js'; s.onload = () => ok(window.ZXing); s.onerror = bad; document.head.appendChild(s);
  }));

  function beep() {
    try { navigator.vibrate && navigator.vibrate(60); } catch (e) { /* unsupported */ }
    try { const c = new (window.AudioContext || window.webkitAudioContext)(), o = c.createOscillator(), g = c.createGain(); o.frequency.value = 1200; g.gain.value = .08; o.connect(g); g.connect(c.destination); o.start(); o.stop(c.currentTime + .08); o.onended = () => c.close(); } catch (e) { /* blocked */ }
  }

  /* Opens the camera overlay; resolves with the scanned text (or null when closed). */
  W.cameraScan = function (title) {
    return new Promise(resolve => {
      const box = document.createElement('div');
      box.className = 'cam-ov';
      box.innerHTML = `<div class="cam-box"><div class="cam-h"><b>${W.esc(title || '扫码')}</b><button type="button" class="cam-x">✕</button></div>
        <video playsinline muted autoplay></video><p class="cam-st">正在打开摄像头…</p>
        <form class="cam-man"><input placeholder="扫不出来？手动输入"><button>确认</button></form></div>`;
      (document.querySelector('dialog[open]') || document.body).appendChild(box);
      const video = box.querySelector('video'), st = box.querySelector('.cam-st');
      let stream = null, timer = null, reader = null, done = false;
      const finish = v => {
        if (done) return; done = true;
        clearInterval(timer); try { reader && reader.reset(); } catch (e) { /* stopped */ }
        if (stream) stream.getTracks().forEach(t => t.stop());
        box.remove(); resolve(v);
      };
      box.querySelector('.cam-x').onclick = () => finish(null);
      box.querySelector('.cam-man').onsubmit = e => { e.preventDefault(); const v = e.target.querySelector('input').value.trim(); if (v) finish(v); };
      (async () => {
        if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { st.textContent = '这个页面不能用摄像头（需要 https），请用扫描枪或手动输入。'; return; }
        try {
          stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}}, audio: false});
          if (done) return stream.getTracks().forEach(t => t.stop());
          video.srcObject = stream; await video.play();
          st.textContent = '把条码 / 二维码放在画面中间';
          const hit = v => { if (v && !done) { beep(); finish(v.trim()); } };
          let native = null;
          if ('BarcodeDetector' in window) {
            try { const have = BarcodeDetector.getSupportedFormats ? await BarcodeDetector.getSupportedFormats() : FORMATS; const f = FORMATS.filter(x => have.includes(x)); if (f.length) native = new BarcodeDetector({formats: f}); } catch (e) { native = null; }
          }
          if (native) {
            let busy = false;
            timer = setInterval(async () => { if (busy || done) return; busy = true; try { const c = (await native.detect(video)).find(x => x.rawValue); hit(c && c.rawValue); } catch (e) { /* frame */ } busy = false; }, 200);
          } else {
            const Z = await loadZxing();
            reader = new Z.BrowserMultiFormatReader(undefined, 250);
            reader.decodeFromStream(stream, video, r => { if (r) hit(r.getText()); }).catch(() => {});
          }
        } catch (e) {
          st.textContent = e && e.name === 'NotAllowedError' ? '摄像头权限没有打开：在浏览器设置里允许后重试，或手动输入。' : '打不开摄像头，请用扫描枪或手动输入。';
        }
      })();
    });
  };

  /* A field is a scan field when it says so: data-scan, a placeholder with 扫, or a PDA step hint with 扫. */
  const isScanField = el => el.tagName === 'INPUT' && !el.dataset.camDone && !['number', 'hidden', 'checkbox', 'radio', 'file', 'date', 'time', 'password'].includes(el.type) &&
    (el.dataset.scan !== undefined || /扫/.test(el.placeholder || '') || /扫/.test((el.closest('.step') && el.closest('.step').querySelector('.hint') || {}).textContent || ''));
  function scanify(root) {
    (root.querySelectorAll ? root.querySelectorAll('input') : []).forEach(el => {
      if (!isScanField(el)) return;
      el.dataset.camDone = '1';
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'cam-btn'; b.title = '用摄像头扫'; b.setAttribute('aria-label', '用摄像头扫');
      b.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2"/><path d="M7 12h10"/></svg>';
      b.onclick = async () => {
        const v = await W.cameraScan((el.closest('.step') && el.closest('.step').querySelector('.hint') || {}).firstChild?.textContent || el.placeholder || '扫码');
        if (v == null) return;
        el.value = v; el.focus();
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
      };
      const wrap = document.createElement('span');
      wrap.className = 'cam-wrap';
      el.parentNode.insertBefore(wrap, el); wrap.appendChild(el); wrap.appendChild(b);
    });
  }
  const start = () => { scanify(document.body); new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => n.nodeType === 1 && scanify(n.parentNode || n)))).observe(document.body, {childList: true, subtree: true}); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
  W.scanify = scanify;
})();
