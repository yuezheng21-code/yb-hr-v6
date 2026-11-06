import { useLang } from '../context/LangContext.jsx';
import { formatNumber, formatDate } from '../i18n/locale.js';
import { formatCount } from '../i18n/counts.js';
import { brandCompanyName } from '../brand.js';
import { currentLanguage, direction } from '../i18n/locale.js';
import { uiText } from '../i18n/uiText.js';
import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Modal } from './Modal.jsx';

const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/** Opens a print window: credit-card size badges (85.6 × 54 mm), 10 per A4 sheet, with cut marks. */
export function badgeHtml(cards, company = null, lang = currentLanguage()) {
  company = company || brandCompanyName(lang);
  const tr = (text, values) => esc(uiText(text, lang, values));
  const card = c => `<div class="card">
      <div class="band"><span>${esc(company)}</span><span>${tr('现场工牌')}</span></div>
      <div class="body">
        <div class="who"><b><bdi>${esc(c.name)}</bdi></b><span>${tr('工号')} <bdi>${esc(c.emp_no)}</bdi></span>${c.warehouse_code ? `<span>${tr('仓库')} <bdi>${esc(c.warehouse_code)}</bdi></span>` : ''}
          <em>${tr('在现场平板扫二维码打卡、开工')}</em></div>
        <div class="qr">${c.qr_svg.replace(/<\?xml[^>]*>/, '')}<code>${esc(c.badge_code)}</code></div>
      </div>
      <div class="foot"><span>${tr('第 {count} 张', { count: c.badge_seq })}${c.badge_seq > 1 ? ' · ' + tr('旧卡已作废') : ''}</span><span>${tr('拾到请交还仓库')}</span></div>
    </div>`;
  return `<!doctype html><html lang="${esc(lang)}" dir="${direction(lang)}"><head><meta charset="utf-8"><title>${esc(formatCount(cards.length, 'badges', lang))}</title><style>
    @page { size: A4; margin: 10mm; }
    * { box-sizing: border-box; } body { margin: 0; font-family: 'Noto Sans Arabic', 'Noto Sans SC', Tahoma, system-ui, sans-serif; color: #1c2430; }
    .sheet { display: grid; grid-template-columns: repeat(2, 85.6mm); grid-auto-rows: 54mm; gap: 4mm 6mm; justify-content: center; }
    .card { width: 85.6mm; height: 54mm; border: 0.3mm dashed #b9bcc2; padding: 3.2mm 3.6mm; display: flex; flex-direction: column; break-inside: avoid; background: #fff; }
    .band { display: flex; justify-content: space-between; font-size: 2.6mm; letter-spacing: normal; border-bottom: 0.4mm solid #1c2430; padding-bottom: 1.2mm; }
    .band span:last-child { color: #a8864f; }
    .body { flex: 1; display: flex; gap: 3mm; align-items: center; min-height: 0; }
    .who { flex: 1; display: flex; flex-direction: column; gap: 0.8mm; min-width: 0; }
    .who b { font-size: 5.4mm; line-height: 1.1; overflow-wrap: anywhere; } .who span { font-size: 2.8mm; }
    .who em { font-style: normal; font-size: 2.2mm; color: #5a6472; margin-top: 1.5mm; }
    .qr { width: 30mm; display: flex; flex-direction: column; align-items: center; } .qr svg { width: 28mm; height: 28mm; }
    .qr code { direction: ltr; unicode-bidi: isolate; font: 600 2.6mm/1.2 ui-monospace, monospace; letter-spacing: .2mm; margin-top: .6mm; }
    .foot { display: flex; justify-content: space-between; font-size: 2.1mm; color: #8a909a; border-top: 0.2mm solid #dcd9d2; padding-top: 1mm; }
    .hint { font-size: 12px; color: #5a6472; text-align: center; margin: 0 0 6mm; } @media print { .hint { display: none; } }
  </style></head><body><p class="hint">${tr('按实际大小打印（不要“适合页面”）。沿虚线剪下，建议过塑或放进卡套；可贴在工作证背面。')}</p>
  <div class="sheet">${cards.map(card).join('')}</div><script>setTimeout(() => print(), 300)</script></body></html>`;
}

export function printBadges(cards, company = null, target = null) {
  const w = target || window.open('', '_blank');
  if (!w) { window.alert(uiText('浏览器拦截了打印窗口，请允许弹出窗口后重试')); return; }
  w.document.write(badgeHtml(cards, company));
  w.document.close();
}

/** 工牌: who at this site has a card, print new ones, replace lost ones (old card stops working), void. */
export default function BadgeCards({ token, warehouse, onClose }) {
  const toast = useToast();
  const { ui, lang } = useLang();
  const [rows, setRows] = useState(null);
  const [picked, setPicked] = useState([]);
  const [busy, setBusy] = useState(false);

  const load = () => api(`/api/v1/badges?warehouse_code=${encodeURIComponent(warehouse)}`, { token }).then(setRows).catch(e => toast(e.message, 'err'));
  useEffect(() => { load(); }, [warehouse]); // eslint-disable-line react-hooks/exhaustive-deps

  const go = async reissue => {
    if (reissue && !window.confirm(ui('给选中的 {count} 人补发新工牌？他们手上的旧卡会立刻失效。', { count: formatNumber(picked.length, lang) }))) return;
    const win = window.open('', '_blank');  // open on the tap: after the server call the browser would block it
    if (!win) { toast('浏览器拦截了打印窗口，请允许本站弹出窗口后重试', 'err'); return; }
    win.document.write(`<p style="font-family:sans-serif;padding:24px">${esc(uiText('正在生成工牌…'))}</p>`);
    setBusy(true);
    try {
      const cards = await api('/api/v1/badges/cards', { method: 'POST', token, body: { employee_ids: picked, reissue } });
      win.document.open();
      printBadges(cards, null, win);
      setPicked([]); load();
    } catch (e) { win.close(); toast(e.message, 'err'); } finally { setBusy(false); }
  };
  const revoke = async r => {
    if (!window.confirm(ui('作废 {name} 的工牌？作废后这张卡不能再打卡，可以随时补发新卡。', { name: '\u2068' + r.name + '\u2069' }))) return;
    try { await api(`/api/v1/badges/${r.employee_id}/revoke`, { method: 'POST', token }); toast('已作废', 'ok'); load(); } catch (e) { toast(e.message, 'err'); }
  };
  const missing = (rows || []).filter(r => !r.has_badge).map(r => r.employee_id);

  return (
    <div data-no-i18n><Modal wide title={<>{ui("工牌")} · <bdi>{warehouse}</bdi></>} onClose={onClose}
      footer={<>
        <button className="mz-btn" disabled={busy || !missing.length} onClick={() => setPicked(missing)}>{ui('选中还没有工牌的 {count} 人', { count: formatNumber(missing.length, lang) })}</button>
        <button className="mz-btn" disabled={busy || !picked.length} onClick={() => go(true)}>{ui("补发选中（旧卡作废）")}</button>
        <button className="mz-btn mz-btn-primary" disabled={busy || !picked.length} onClick={() => go(false)}>{ui('打印选中')} {formatNumber(picked.length, lang)}</button>
      </>}>
      <p className="tm" style={{ margin: '0 0 10px', lineHeight: 1.7 }}>
        {ui('工牌二维码是随机码，输入工号不能打卡。补发后旧码立即失效；离职后工牌自动失效。重复打印已有工牌不会换码。手机“我的作业”中的电子工牌与纸质工牌相同。')}
      </p>
      {!rows ? <div className="tm">{ui("加载中…")}</div> : (
        <table className="ws-t" style={{ width: '100%' }}>
          <thead><tr><th style={{ width: 32 }}><input type="checkbox" aria-label={ui("全选")} checked={rows.length > 0 && picked.length === rows.length} onChange={e => setPicked(e.target.checked ? rows.map(r => r.employee_id) : [])} /></th>
            <th>{ui("姓名")}</th><th>{ui("工号")}</th><th>{ui("工牌")}</th><th /></tr></thead>
          <tbody>{rows.map(r => (
            <tr key={r.employee_id}>
              <td><input type="checkbox" aria-label={ui("选择员工 {name}", { name: r.name })} checked={picked.includes(r.employee_id)} onChange={() => setPicked(p => p.includes(r.employee_id) ? p.filter(x => x !== r.employee_id) : [...p, r.employee_id])} /></td>
              <td><bdi>{r.name}</bdi></td><td><bdi>{r.emp_no}</bdi></td>
              <td>{r.has_badge ? <span className="mj-tag ok">{ui('第 {count} 张', { count: formatNumber(r.badge_seq, lang) })} · {formatDate(r.issued_at?.slice(0, 10), lang)}</span> : <span className="mj-tag warn">{ui("还没有")}</span>}</td>
              <td>{r.has_badge && <button className="mz-btn mz-btn-s" onClick={() => revoke(r)}>{ui("作废")}</button>}</td>
            </tr>
          ))}</tbody>
        </table>
      )}
      {rows && !rows.length && <div className="tm">{ui("这个仓库还没有分配员工")}</div>}
    </Modal></div>
  );
}
