import { useLang } from '../context/LangContext.jsx';
import { formatMoney, formatNumber } from '../i18n/locale.js';
import { useState, useEffect } from 'react';
import { api } from '../services/api.js';
import { useToast } from '../context/ToastContext.jsx';
import { Loading } from '../components/Spinner.jsx';
import { openFile } from './PersonnelFile.jsx';


export default function MyPayslips({ token }) {
  const showToast = useToast();
  const { ui } = useLang();
  const [list, setList] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => { api('/api/v1/finance/my/payslips', { token }).then(setList).catch(e => setErr(e.sourceMessage || e.message)); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (err) return <div className="mz-empty">{ui(err)}</div>;
  if (!list) return <Loading />;
  return <PayslipList list={list} onOpen={s => openFile(`/api/v1/finance/my/payslips/${s.id}/pdf`, token).catch(e => showToast(e.message, 'err'))} />;
}

export function PayslipList({ list, onOpen }) {
  const { ui, lang } = useLang();
  const eur = v => formatMoney(v, lang);
  return (
    <div className="mz" data-no-i18n>
      <div className="mz-head"><div><div className="mz-title">{ui("我的工资条")}</div><div className="mz-sub">{ui("点击查看或下载工资条 PDF")}</div></div></div>
      {!list.length ? <div className="mz-card"><div className="mz-empty">{ui("还没有已签发的工资条")}</div></div> : (
        <div className="mz-grid" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))' }}>
          {list.map(s => (
            <button key={s.id} className="mz-card" style={{ textAlign: 'start', cursor: 'pointer', font: 'inherit', color: 'inherit' }}
              onClick={() => onOpen(s)}>
              <div className="mz-kpi-l">{s.period}</div>
              <div className="mz-kpi-v" style={{ fontSize: 24 }}>{eur(s.payout)}</div>
              <div className="mz-kpi-n">{ui("实发")} · {ui("税前")} {eur(s.gross)}</div>
              <div className="mz-muted" style={{ marginTop: 8 }}>{ui('天数：{count}', { count: formatNumber(s.work_days, lang) })} · {ui('小时数：{count}', { count: formatNumber(s.total_hours, lang) })}{s.has_statutory ? '' : ' · ' + ui('税和社保明细请查看工资核算')}</div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
