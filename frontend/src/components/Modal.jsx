import { useLang } from '../context/LangContext.jsx';
import { X } from 'lucide-react';

export function Modal({ title, onClose, children, footer, wide }) {
  const { ui } = useLang();
  return (
    <div className="mo" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="md" style={wide ? { maxWidth: 960 } : {}}>
        <div className="md-h">
          <h3>{title}</h3>
          <button className="md-x" aria-label={ui("关闭")} onClick={onClose}><X size={16} strokeWidth={1.75} /></button>
        </div>
        <div className="md-b">{children}</div>
        {footer && <div className="md-f">{footer}</div>}
      </div>
    </div>
  );
}
