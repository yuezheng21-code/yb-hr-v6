import { useEffect, useState } from 'react';
import { ArrowLeftRight, Check, LogIn, LogOut, MapPin } from 'lucide-react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { formatDate } from '../i18n/locale.js';
import { uiText as ui } from '../i18n/uiText.js';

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
  const { lang } = useLang();
  const tr = (source, values) => ui(source, lang, values);
  const [info, setInfo] = useState(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  // F-P6 (issue #128 topic 3): several packages here — the last used is pre-selected, the punch button sends it (one tap)
  const [pkg, setPkg] = useState(null);
  const [switchTo, setSwitchTo] = useState(null);

  useEffect(() => {
    api(`/api/v1/clock/qr/${encodeURIComponent(qr)}`, { token }).then(i => { setInfo(i); setPkg(i.last_package_id || null); }).catch(e => setErr(e.message));
  }, [qr, token]);

  // choice: only when the open shift of yesterday is older than 10 h (next === 'choose', 实施总计划 0.13)
  const confirm = async (choice, packageId) => {
    setBusy(true);
    setErr('');
    try {
      const position = await quickPosition();
      // R3-P1: without a package the punch is recorded at once (待归属); the answer brings the buttons for a tap within 2 minutes
      const r = await api('/api/v1/clock/qr', { method: 'POST', token, body: { token: qr, ...(position || {}), ...(choice ? { choice } : {}), ...(packageId ? { work_package_id: packageId } : { ask_package: true }) } });
      setResult(r);
      if (r.needs_package) setPkg(r.last_package_id || null);
    } catch (e) {
      if (e.detail?.code === 'open_shift_choice') setInfo(i => ({ ...i, next: 'choose', ...e.detail }));
      setErr(e.message);
    }
    finally { setBusy(false); }
  };
  // 换包 during the shift: the shift ends on its package this minute and a new segment starts on the chosen one
  const doSwitch = async () => {
    setBusy(true);
    setErr('');
    try {
      setResult({ ...(await api('/api/v1/clock/switch', { method: 'POST', token, body: { work_package_id: switchTo, warehouse_code: info.warehouse_code } })), warehouse_name: info.warehouse_name });
    } catch (e) { setErr(e.message); }
    finally { setBusy(false); }
  };
  // R3-P1: the tap after the punch attaches the package to the clock-in just recorded (POST /clock/pick, within 2 minutes)
  const doPick = async () => {
    setBusy(true);
    setErr('');
    try {
      const r = await api('/api/v1/clock/pick', { method: 'POST', token, body: { event_id: result.event_id, work_package_id: pkg } });
      setResult(x => ({ ...x, needs_package: false, picked: true, linked: r.linked, picked_no: r.package_no, site_note: r.site_note }));
    } catch (e) { setErr(e.message); }
    finally { setBusy(false); }
  };

  const isIn = info?.next === 'in';
  const choose = info?.next === 'choose';
  const choices = info?.package_choices || [];
  const switchChoices = info?.switch_choices || [];
  const pkgLabel = c => <><bdi>{c.package_no}</bdi> · <bdi>{c.name || ''}</bdi></>;
  const needPkg = isIn && choices.length > 0 && !pkg;   // the punch is still recorded (待归属), never held back
  return (
    <div className="qrclock" data-no-i18n>
      {err && <div className="qrclock-err">{tr(err)}</div>}
      {!info && !err && <div className="tm">{tr('读取二维码…')}</div>}
      {info && !result && (
        <>
          <div className="qrclock-site"><MapPin size={18} /><bdi>{info.warehouse_name}</bdi> · {tr(info.label)}</div>
          <div className="qrclock-who"><bdi>{info.employee}</bdi></div>
          {info.site_note && <div className="tm" style={{ textAlign: 'center' }}>{tr(info.site_note)}</div>}
          {choose ? (
            <>
              <div className="tm" style={{ textAlign: 'center' }}>{tr(info.message)}</div>
              <button className="qrclock-btn out" disabled={busy} onClick={() => confirm('close_previous')}>
                <LogOut size={30} /><span>{tr(busy ? '提交中…' : '昨天的班下班')}</span>
              </button>
              {(!info.choices || info.choices.some(c => c.value === 'start_today')) && (   // R-P7: offered only when it can be recorded
                <button className="qrclock-btn in" disabled={busy} onClick={() => confirm('start_today')}>
                  <LogIn size={30} /><span>{tr(busy ? '提交中…' : '今天上班')}</span>
                </button>)}
              <div className="tm" style={{ textAlign: 'center' }}>{tr('选「今天上班」：昨天那一班保留为没有下班时间，组长会收到更正任务，和你核对实际下班时间。')}</div>
            </>
          ) : (
            <>
              {isIn && choices.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8, width: '100%' }} role="radiogroup" aria-label={tr('这一班的工作包')}>
                  <div className="tm" style={{ textAlign: 'center' }}>{tr(info.last_package_id ? '上次用的工作包已经选好，点「上班打卡」确认；做别的就先点那个。' : '先点这一班做的工作包，再点「上班打卡」。')}</div>
                  {choices.map(c => (
                    <button key={c.work_package_id} type="button" role="radio" aria-checked={pkg === c.work_package_id}
                      className={`mz-btn${pkg === c.work_package_id ? ' mz-btn-p' : ''}`} onClick={() => setPkg(c.work_package_id)}>
                      {pkg === c.work_package_id && <Check size={16} />} {pkgLabel(c)}
                      {c.work_package_id === info.last_package_id ? tr('（上次）') : ''}{c.blocked ? tr('（要 HR 核对，记待归属）') : ''}
                    </button>
                  ))}
                </div>
              )}
              <button className={`qrclock-btn ${isIn ? 'in' : 'out'}`} disabled={busy} onClick={() => confirm(undefined, isIn ? pkg : null)}>
                {isIn ? <LogIn size={30} /> : <LogOut size={30} />}
                <span>{tr(busy ? '提交中…' : isIn ? '上班打卡' : '下班打卡')}</span>
              </button>
              {needPkg && <div className="tm" style={{ textAlign: 'center' }}>{tr('没选工作包也可以先打卡：照常记上班（「待归属」），打卡后 2 分钟内还可以点选。')}</div>}
              {!isIn && <div className="tm" style={{ textAlign: 'center' }}>{tr('下班会自动暂停你手上未完成的作业。')}</div>}
              {!isIn && switchChoices.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8, width: '100%', marginTop: 8 }}>
                  <div className="fw6" style={{ textAlign: 'center' }}><ArrowLeftRight size={16} /> {tr('换包：上班中改做另一个工作包')}</div>
                  {switchChoices.map(c => {
                    const current = c.work_package_id === info.current_package_id;
                    return (
                      <button key={c.work_package_id} type="button" disabled={current || busy}
                        className={`mz-btn${switchTo === c.work_package_id ? ' mz-btn-p' : ''}`} onClick={() => setSwitchTo(c.work_package_id)}>
                        {switchTo === c.work_package_id && <Check size={16} />} {pkgLabel(c)}{current ? tr('（现在）') : ''}{c.blocked ? tr('（要 HR 核对）') : ''}
                      </button>
                    );
                  })}
                  <button className="mz-btn mz-btn-p" disabled={!switchTo || busy} onClick={doSwitch}>{tr('确认换包')}</button>
                  <div className="tm" style={{ textAlign: 'center' }}>{tr('现在这一段到这一分钟结束，新的一段从这一分钟开始，工时按段分到各自的工作包。')}</div>
                </div>
              )}
            </>
          )}
          {onCancel && <button className="mz-btn mz-btn-s" onClick={onCancel}>{tr('取消')}</button>}
        </>
      )}
      {result && (
        <>
          <div className="qrclock-ok">{result.switched ? <>{tr('已换包')} → <bdi>{result.to_package_no || ''}</bdi></> : tr(result.clock_type === 'in' ? '已上班' : '已下班')} · <bdi>{result.clock_time}</bdi>{result.picked ? <> · <bdi>{result.picked_no || ''}</bdi></> : ''}</div>
          {result.needs_package && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, width: '100%' }} role="radiogroup" aria-label={tr('这一班的工作包')}>
              <div className="tm" style={{ textAlign: 'center' }}>{tr(result.message)}</div>
              {(result.package_choices || []).map(c => (
                <button key={c.work_package_id} type="button" role="radio" aria-checked={pkg === c.work_package_id}
                  className={`mz-btn${pkg === c.work_package_id ? ' mz-btn-p' : ''}`} onClick={() => setPkg(c.work_package_id)}>
                  {pkg === c.work_package_id && <Check size={16} />} {pkgLabel(c)}
                  {c.work_package_id === result.last_package_id ? tr('（上次）') : ''}{c.blocked ? tr('（要 HR 核对，记待归属）') : ''}
                </button>
              ))}
              <button className="mz-btn mz-btn-p" disabled={!pkg || busy} onClick={doPick}>{tr('确认工作包')}</button>
            </div>
          )}
          {result.site_note && !result.needs_package && <div className="tm" style={{ textAlign: 'center' }}>{tr(result.site_note)}</div>}
          {result.missing_clock_out && <div className="tm" style={{ textAlign: 'center' }}><bdi>{formatDate(result.missing_clock_out.work_date, lang)}</bdi> <bdi>{result.missing_clock_out.clock_time}</bdi> {tr('上班的那一班没有下班卡，已通知组长和你核对更正。')}</div>}
          <div className="qrclock-site"><MapPin size={18} /><bdi>{result.warehouse_name}</bdi></div>
          <button className="mz-btn mz-btn-p" onClick={() => onDone && onDone(result)}>{tr(result.clock_type === 'in' || result.switched ? '去选今天的作业' : '完成')}</button>
        </>
      )}
    </div>
  );
}

