import { useState } from 'react';
import { Modal } from './Modal.jsx';
import { useLang } from '../context/LangContext.jsx';
import MyOnboarding, { OnboardingBanner, useMyOnboarding } from './MyOnboarding.jsx';

/** 入职材料 (F-47) for an office hire: the same list the worker app shows, behind a line at the top of the office
 *  screens. Nothing is rendered for the accounts that owe nothing — that is everybody but a new hire. */
export default function OfficeOnboarding({ token }) {
  const { ui } = useLang();
  const [data, , setData] = useMyOnboarding(token);
  const [open, setOpen] = useState(false);
  if (!data?.case) return null;
  return <>
    <div style={{ padding: '0 20px' }}><OnboardingBanner data={data} onOpen={() => setOpen(true)} /></div>
    {open && <Modal title={ui('入职材料')} onClose={() => setOpen(false)}><MyOnboarding token={token} data={data} onChange={setData} /></Modal>}
  </>;
}
