import { useEffect, useState } from 'react';
import { LogIn, LogOut, MapPin } from 'lucide-react';
import { api } from '../services/api.js';

// The phone's position is sent when it is quickly available; QR alone is enough otherwise.
function quickPosition() {
  return new Promise(resolve => {
    if (!navigator.geolocation) { resolve(null); return; }
    navigator.geolocation.getCurrentPosition(
      p => resolve({ latitude: p.coords.latitude, longitude: p.coords.longitude, accuracy_m: p.coords.accuracy }),
      () => resolve(null),
      { enableHighAccuracy: true, timeout: 6000, maximumAge: 30000 },
    );
  });
}

export function qrTokenFrom(text) {
  const value = String(text || '').trim();
  try { return new URL(value).searchParams.get('qr') || value; } catch { return value; }
}

/** Scanning the site QR: shows where and whether this is clock-in or clock-out, one tap to confirm. */
export default function QrClock({ token, qr, onDone, onCancel }) {
  const [info, setInfo] = useState(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);

  useEffect(() => {
    api(`/api/v1/clock/qr/${encodeURIComponent(qr)}`, { token }).then(setInfo).catch(e => setErr(e.message));
  }, [qr, token]);

  // choice: only when the open shift of yesterday is older than 10 h (next === 'choose', 实施总计划 0.13)
  const confirm = async choice => {
    setBusy(true);
    setErr('');
    try {
      const position = await quickPosition();
      setResult(await api('/api/v1/clock/qr', { method: 'POST', token, body: { token: qr, ...(position || {}), ...(choice ? { choice } : {}) } }));
    } catch (e) {
      if (e.detail?.code === 'open_shift_choice') setInfo(i => ({ ...i, next: 'choose', ...e.detail }));
      setErr(e.message);
    }
    finally { setBusy(false); }
  };

  const isIn = info?.next === 'in';
  const choose = info?.next === 'choose';
  return (
    <div className="qrclock">
      {err && <div className="qrclock-err">{err}</div>}
      {!info && !err && <div className="tm">读取二维码…</div>}
      {info && !result && (
        <>
          <div className="qrclock-site"><MapPin size={18} />{info.warehouse_name} · {info.label}</div>
          <div className="qrclock-who">{info.employee}</div>
          {info.site_note && <div className="tm" style={{ textAlign: 'center' }}>{info.site_note}</div>}
          {choose ? (
            <>
              <div className="tm" style={{ textAlign: 'center' }}>{info.message}</div>
              <button className="qrclock-btn out" disabled={busy} onClick={() => confirm('close_previous')}>
                <LogOut size={30} /><span>{busy ? '提交中…' : '昨天的班下班'}</span>
              </button>
              {(!info.choices || info.choices.some(c => c.value === 'start_today')) && (   // R-P7: offered only when it can be recorded
                <button className="qrclock-btn in" disabled={busy} onClick={() => confirm('start_today')}>
                  <LogIn size={30} /><span>{busy ? '提交中…' : '今天上班'}</span>
                </button>)}
              <div className="tm" style={{ textAlign: 'center' }}>选「今天上班」：昨天那一班保留为没有下班时间，组长会收到更正任务，和你核对实际下班时间。</div>
            </>
          ) : (
            <>
              <button className={`qrclock-btn ${isIn ? 'in' : 'out'}`} disabled={busy} onClick={() => confirm()}>
                {isIn ? <LogIn size={30} /> : <LogOut size={30} />}
                <span>{busy ? '提交中…' : isIn ? '上班打卡' : '下班打卡'}</span>
              </button>
              {!isIn && <div className="tm" style={{ textAlign: 'center' }}>下班会自动暂停你手上未完成的作业。</div>}
            </>
          )}
          {onCancel && <button className="mz-btn mz-btn-s" onClick={onCancel}>取消</button>}
        </>
      )}
      {result && (
        <>
          <div className="qrclock-ok">{result.clock_type === 'in' ? '已上班' : '已下班'} · {result.clock_time}</div>
          {result.site_note && <div className="tm" style={{ textAlign: 'center' }}>{result.site_note}</div>}
          {result.missing_clock_out && <div className="tm" style={{ textAlign: 'center' }}>{result.missing_clock_out.work_date.slice(5)} {result.missing_clock_out.clock_time} 上班的那一班没有下班卡，已通知组长和你核对更正。</div>}
          <div className="qrclock-site"><MapPin size={18} />{result.warehouse_name}</div>
          <button className="mz-btn mz-btn-p" onClick={() => onDone && onDone(result)}>{result.clock_type === 'in' ? '去选今天的作业' : '完成'}</button>
        </>
      )}
    </div>
  );
}
