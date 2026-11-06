import { useLang } from '../context/LangContext.jsx';

/**
 * Flowchart: every step is a node, connected left to right.
 * steps = [{ label, n?, sub?, state: 'done'|'cur'|'todo'|'bad'|'jam', tag?, onClick? }]
 * done = passed · cur = work waiting here · bad = 断点 (flow stopped, link before it drawn broken)
 * · jam = 堵点 (work piling up). The waiting node holding the most work (≥ jamAt) becomes a 堵点.
 */
export function markJam(steps, jamAt = 5) {
  let max = -1, at = -1;
  steps.forEach((st, i) => { if (st.state === 'cur' && Number(st.n) > max) { max = Number(st.n); at = i; } });
  return steps.map((st, i) => (i === at && max >= jamAt ? { ...st, state: 'jam' } : st));
}

export default function Flow({ steps, jamAt }) {
  const { ui } = useLang();
  const marked = markJam(steps, jamAt);
  return (
    <div className="hflow">
      {marked.map((st, i) => {
        const tag = st.tag || (st.state === 'bad' ? '断点' : st.state === 'jam' ? '堵点' : '');
        return (
          <div key={i} className="hf-seg">
            {i > 0 && <div className={`hf-link${marked[i - 1].state === 'done' ? ' done' : ''}${st.state === 'bad' ? ' broken' : ''}`} />}
            <button type="button" className={`hf-node ${st.state || 'todo'}${st.onClick ? ' click' : ''}`} onClick={st.onClick} disabled={!st.onClick}>
              <span className="hf-dot">{st.state === 'done' && st.n == null ? '✓' : st.n ?? i + 1}</span>
              <span className="hf-l">{ui(st.label)}</span>
              {st.sub && <span className="hf-s">{ui(st.sub)}</span>}
              {tag && <span className="hf-tag">{ui(tag)}</span>}
            </button>
          </div>
        );
      })}
    </div>
  );
}
