/**
 * Flowchart: connected step nodes. steps = [{ label, n?, sub?, state: 'done'|'cur'|'todo'|'bad', onClick? }]
 * Green = done, pulsing blue = where it stands now, red = stopped, grey = still to come.
 */
export default function Flow({ steps }) {
  return (
    <div className="hflow">
      {steps.map((st, i) => (
        <div key={i} className="hf-seg">
          {i > 0 && <div className={`hf-link${steps[i - 1].state === 'done' ? ' done' : ''}`} />}
          <button type="button" className={`hf-node ${st.state || 'todo'}${st.onClick ? ' click' : ''}`} onClick={st.onClick} disabled={!st.onClick}>
            <span className="hf-dot">{st.state === 'done' ? '✓' : st.n ?? i + 1}</span>
            <span className="hf-l">{st.label}</span>
            {st.sub && <span className="hf-s">{st.sub}</span>}
          </button>
        </div>
      ))}
    </div>
  );
}
