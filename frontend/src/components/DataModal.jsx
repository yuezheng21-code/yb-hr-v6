import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { Modal } from './Modal.jsx';

const show = v => (v == null || v === '' ? '—' : Array.isArray(v) ? v.map(show).join('；')
  : typeof v === 'object' ? Object.entries(v).map(([k, x]) => `${k}: ${show(x)}`).join('，') : typeof v === 'boolean' ? (v ? '是' : '否') : String(v));

function Table({ rows, labels, formats, wrap }) {
  const cols = [...new Set(rows.flatMap(r => Object.keys(r)))].filter(c => !labels || labels[c] !== null);
  return (
    <table className="ws-t dm-t"><thead><tr>{cols.map(c => <th key={c}>{labels?.[c] || c}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i}>{cols.map(c => <td key={c} className={wrap?.includes(c) ? 'dm-wrap' : undefined}>{formats?.[c] && r[c] != null ? formats[c](r[c], r) : show(r[c])}</td>)}</tr>)}</tbody></table>
  );
}

/** Shows what an endpoint returns, without a page of its own: a list as a table, a map of rows as a
  *  table with its key first, groups of settings as blocks, plain values as label / value. */
export function DataView({ data, labels, keyLabel = '', formats, wrap }) {
  if (data == null) return <div className="tm">加载中…</div>;
  if (Array.isArray(data)) return data.length ? <Table rows={data.map(r => (typeof r === 'object' ? r : { 值: r }))} labels={labels} formats={formats} wrap={wrap} /> : <div className="tm">没有记录</div>;
  const entries = Object.entries(data);
  const objects = entries.length && entries.every(([, v]) => v && typeof v === 'object' && !Array.isArray(v));
  const sameShape = objects && entries.every(([, v]) => Object.keys(v).join() === Object.keys(entries[0][1]).join());
  if (sameShape) return <Table rows={entries.map(([k, v]) => ({ [keyLabel || '项目']: k, ...v }))} labels={labels} />;
  if (objects)  // groups of different settings: one block each
    return <div className="dm-kv">{entries.map(([k, v]) => <div key={k} className="dm-sub"><h4>{labels?.[k] || k}</h4><DataView data={v} labels={labels} /></div>)}</div>;
  return (
    <div className="dm-kv">{entries.map(([k, v]) => (
      Array.isArray(v) && v.length && typeof v[0] === 'object'
        ? <div key={k} className="dm-sub"><h4>{labels?.[k] || k}</h4><Table rows={v} labels={labels} /></div>
        : v && typeof v === 'object' && !Array.isArray(v)
          ? <div key={k} className="dm-sub"><h4>{labels?.[k] || k}</h4><DataView data={v} labels={labels} /></div>
          : <div key={k} className="dm-row"><span>{labels?.[k] || k}</span><b>{show(v)}</b></div>
    ))}</div>
  );
}

export default function DataModal({ token, title, path, labels, keyLabel, hint, formats, wrap, children, onClose }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    setData(null); setErr('');
    if (path) api(path, { token }).then(setData).catch(e => setErr(e.message));
  }, [path, token]);
  return (
    <Modal wide title={title} onClose={onClose}>
      {hint && <p className="tm" style={{ margin: '0 0 10px', lineHeight: 1.6 }}>{hint}</p>}
      {children}
      {err ? <div className="mz-empty">{err}</div> : <DataView data={data} labels={labels} keyLabel={keyLabel} formats={formats} wrap={wrap} />}
    </Modal>
  );
}
