/* 「补登面单」 (0.10): a parcel packed without the warehouse's label is 「待面单」 and cannot go on a truck. When the label
   comes, scan (or type) its tracking number and, if the warehouse sent the label as a file, add it; this posts
   POST /api/v2/packages/{id}/label and the parcel can be handed over. The WMS never makes a label itself.
   Shared by the console (打包复核 / 出库交接) and the PDA (打包复核 / 装车交接). No build step, no dependencies. */
(function () {
  const W = window.W;
  const BY_EXT = {pdf: 'pdf', png: 'png', gif: 'gif', zpl: 'zpl', txt: 'zpl', prn: 'zpl', epl: 'epl'};
  const MAX_CONTENT = 250000;  // LabelAttachIn.label_content max_length
  function base64(buffer) {
    const bytes = new Uint8Array(buffer);
    let s = '';
    for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }
  const AL = {};
  AL.ACCEPT = '.pdf,.png,.gif,.zpl,.txt,.prn,.epl,application/pdf,image/png,image/gif';
  AL.HELP = '扫仓库方面单上的运单号；仓库方发了面单文件（PDF / PNG / ZPL）就一起上传，没有就只登记运单号。补登后才能装车交接。';
  // the request body: tracking number (3+ characters) and, with a file, label_format + label_content. ZPL text that starts
  // with ^XA is stored as text (printed as is); every other file is stored base64 (GET /packages/{id}/label decodes it)
  AL.body = async function (tracking, file) {
    const out = {tracking_no: String(tracking || '').trim()};
    if (out.tracking_no.length < 3) throw new Error('请扫描或输入面单上的运单号（至少 3 位）');
    if (!file) return out;
    const ext = String(file.name || '').split('.').pop().toLowerCase();
    const type = String(file.type || '');
    const fmt = BY_EXT[ext] || (type.includes('pdf') ? 'pdf' : type.includes('png') ? 'png' : type.includes('gif') ? 'gif' : '');
    if (!fmt) throw new Error('面单文件只收 PDF / PNG / GIF / ZPL');
    let content;
    if (fmt === 'zpl') {
      const text = await file.text();
      content = text.trimStart().startsWith('^XA') ? text : base64(new TextEncoder().encode(text));
    } else {
      content = base64(await file.arrayBuffer());
    }
    if (!content) throw new Error('面单文件是空的');
    if (content.length > MAX_CONTENT) throw new Error('面单文件太大（最多约 180 KB）：请让仓库方发小一点的文件，或只登记运单号');
    out.label_format = fmt;
    out.label_content = content;
    return out;
  };
  AL.submit = async function (packageId, tracking, file) {
    const body = await AL.body(tracking, file);
    return W.post(`/api/v2/packages/${encodeURIComponent(packageId)}/label`, {...body});
  };
  AL.list = () => W.get('/api/v2/packages/awaiting-label');
  AL.ofOrder = order => ((order && order.packages) || []).filter(p => p.awaiting_label);
  AL.name = p => (p.package_no || '') + (p.order_ref ? ' · 订单 ' + p.order_ref : '') + (p.carrier ? ' · ' + p.carrier : '');
  W.AL = AL;
})();
