import { useState } from 'react';
import Flow, { markJam } from './Flow.jsx';
import Assistant from './Assistant.jsx';
import { useLang } from '../context/LangContext.jsx';

/**
 * ProcessGuide — the same block at the top of every page that is a process:
 * the flowchart (串联图), "现在做什么" with the plain-language how-to of the step that is up now,
 * an optional "怎么做" list of every step, and the 问助手 button.
 *
 * steps = [{ label, sub?, state: 'done'|'cur'|'todo'|'bad'|'jam', help?, onClick? }]
 *   bad = 断点 (the flow is stopped here — handle first), jam = 堵点 (work piling up), cur = up now.
 * facts / warnings are shown to the assistant as the page's numbers and hints (what the page itself displays).
 */
export default function ProcessGuide({ title = '流程', page, path, steps, jamAt, facts, warnings, note, token, children }) {
  const { ui } = useLang();
  const [how, setHow] = useState(false);
  const marked = markJam(steps || [], jamAt);
  const now = marked.find(s => s.state === 'bad') || marked.find(s => s.state === 'jam') || marked.find(s => s.state === 'cur');
  const finished = marked.length > 0 && marked.every(s => s.state === 'done');
  const word = now?.state === 'bad' ? '断点' : now?.state === 'jam' ? '堵点' : '现在做';
  return (
    <div className="mz-card pg">
      <div className="pg-h">
        <span className="pg-t">{ui(title)}</span>
        {note && <span className="mz-muted">{ui(note)}</span>}
        <span className="mz-grow" />
        <button type="button" className="mz-btn mz-btn-s" onClick={() => setHow(!how)}>{ui(how ? '收起说明' : '怎么做')}</button>
        <Assistant token={token} page={page || title} path={path} steps={marked} facts={facts} warnings={warnings} />
      </div>
      <div style={{ overflowX: 'auto' }}><Flow steps={marked} jamAt={Infinity} /></div>
      {now && (
        <div className={`pg-now ${now.state}`}>
          <b>{ui(word)}：{ui(now.label)}</b>
          {now.sub && <span className="mz-muted">{ui(now.sub)}</span>}
          {now.onClick && <button type="button" className="mz-btn mz-btn-s" onClick={now.onClick}>{ui('去处理')}</button>}
          {now.help && <div className="pg-help">{ui(now.help)}</div>}
        </div>
      )}
      {!now && finished && <div className="pg-now done">{ui('这个流程本期已经走完。')}</div>}
      {how && (
        <ol className="pg-steps">
          {marked.map((s, i) => (
            <li key={i} className={s.state || 'todo'}>
              <b>{ui(s.label)}</b>{s.sub && <span className="mz-muted"> · {ui(s.sub)}</span>}
              {s.help && <div className="pg-help">{ui(s.help)}</div>}
            </li>
          ))}
        </ol>
      )}
      {children}
    </div>
  );
}

/** Static flow of phases (e.g. an emergency playbook): the first phase is "up now", the rest to do. */
export function phaseSteps(phases, current = 0) {
  return phases.map((p, i) => ({ label: p.label, sub: p.sub, help: p.help, state: i < current ? 'done' : i === current ? 'cur' : 'todo' }));
}
