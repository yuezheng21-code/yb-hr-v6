import { useEffect, useState } from 'react';
import { api } from '../services/api.js';
import { useLang } from '../context/LangContext.jsx';
import { Modal } from './Modal.jsx';
import MyOnboarding from './MyOnboarding.jsx';

/** 代交入职材料 (F-47, owner 2026-11-20: 「不一定是本人提交，可以由用人仓库的驻仓或者人事专员提交」): the manager of the
 *  person's site, or HR, types the data and photographs the papers the person brought along. What is handed in goes
 *  to HR for the check and is not shown here again (GET /onboarding-docs/for/{id} carries no values). */
export default function HandInFor({ employee, token, toast, onClose }) {
  const { ui } = useLang();
  const base = `/api/v1/onboarding-docs/for/${employee.id}`;
  const [data, setData] = useState(null);
  useEffect(() => { api(base, { token }).then(setData).catch(e => { toast(e.message, 'err'); onClose(); }); }, [base, token]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <Modal title={`${ui('代交入职材料')} · ${employee.name}`} onClose={onClose}>
      <MyOnboarding token={token} data={data} onChange={setData} base={base} forPerson={{ name: employee.name }} />
    </Modal>
  );
}
