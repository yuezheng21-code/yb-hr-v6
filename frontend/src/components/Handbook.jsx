import { figureMarkup } from './handbook/figures.js';

/**
 * 教材 — the reading view of a SOP in the 「教材」 format: body.handbook = { id, n, sum, blocks } beside the ordinary
 * shenyisop-v1 fields (backend/seed/handbook_sops.py; the server validates the blocks on save).
 * Block kinds: ['p', text] · ['ul', [text…]] · ['tb', header, row…] · ['fig', name, args, caption] · ['warn', text] ·
 * ['tip', text] · ['terms', [[中文, Deutsch, English]…]] · ['photo', [text…]] · ['src', [[title, url]…]].
 * Text is rendered as text (React escapes it). Only a figure is markup: it comes from our own figure module, which
 * escapes every value of the data it draws.
 */
function Table({ rows, terms }) {
  const [head, ...body] = rows;
  if (!Array.isArray(head)) return null;
  const wide = head.length >= 4;
  return <div className="hbk-tw"><table className={'hbk-table' + (wide ? ' hbk-wide' : '') + (terms ? ' hbk-terms' : '')}>
    <thead><tr>{head.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
    <tbody>{body.filter(Array.isArray).map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j} data-l={j && head[j] ? head[j] : undefined}>{c}</td>)}</tr>)}</tbody>
  </table></div>;
}

function Block({ block }) {
  if (!Array.isArray(block)) return null;
  const [kind, a, b, c] = block;
  if (kind === 'p') return <p>{a}</p>;
  if (kind === 'ul' && Array.isArray(a)) return <ul>{a.map((x, i) => <li key={i}>{x}</li>)}</ul>;
  if (kind === 'tb') return <Table rows={block.slice(1)} />;
  if (kind === 'fig') {
    const markup = figureMarkup(a, b);
    return markup ? <figure className="hbk-fig"><div dangerouslySetInnerHTML={{ __html: markup }} />{c && <figcaption>{c}</figcaption>}</figure> : null;
  }
  if (kind === 'warn') return <div className="hbk-call hbk-warn"><b>红线</b>{a}</div>;
  if (kind === 'tip') return <div className="hbk-call hbk-tip"><b>提示</b>{a}</div>;
  if (kind === 'terms' && Array.isArray(a)) return <><h4>关键用语</h4><Table terms rows={[['中文', 'Deutsch', 'English'], ...a]} /></>;
  if (kind === 'photo' && Array.isArray(a)) return <><h4>待补的现场照片</h4>
    <div className="hbk-photo">这一章用的是示意图。请现场拍下面这些实物照片（遮掉客户和个人信息），作为这份 SOP 的图片上传：
      <ul>{a.map((x, i) => <li key={i}>{x}</li>)}</ul></div></>;
  if (kind === 'src' && Array.isArray(a)) return <><h4>来源</h4>
    <ul className="hbk-src">{a.filter(x => Array.isArray(x) && /^https?:\/\//.test(x[1] || '')).map((x, i) => <li key={i}><a href={x[1]} target="_blank" rel="noopener noreferrer">{x[0]}</a></li>)}</ul></>;
  return null;
}

export default function Handbook({ chapter }) {
  const blocks = Array.isArray(chapter?.blocks) ? chapter.blocks : [];
  return <article className="hbk">
    {chapter?.sum && <p className="hbk-sum">{chapter.sum}</p>}
    {blocks.map((block, i) => <Block key={i} block={block} />)}
    <p className="hbk-foot">图是结构示意，不是真实标签。平台和承运商的规定会变，表里的数字以当期官方要求和客户入仓要求为准；安全规定以公司的安全须知和现场负责人的指令为准。</p>
  </article>;
}
