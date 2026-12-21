import React, {ReactNode, useId, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {CircleHelp, X} from 'lucide-react';
import {useDialogFocus} from '../accessibility';
import {useT} from '../i18n';

/** Help lives above the current task, without expanding its layout. */
export function HelpDisclosure({label, children}: {label: string; children: ReactNode}) {
  const {t} = useT();
  const [open, setOpen] = useState(false);
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDialogElement>(null);
  const close = () => setOpen(false);
  useDialogFocus(panel, open, close);
  const host = trigger.current?.closest('.window') ?? document.body;
  return <>
    <button ref={trigger} type="button" className="tool-help icon-help help-trigger" title={label} aria-label={label}
      aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={event => { event.currentTarget.focus(); setOpen(true); }}>
      <CircleHelp size={20} aria-hidden="true"/>
    </button>
    {open && createPortal(<dialog ref={panel} id={id} className="help-dialog" role="dialog" aria-modal="true"
      aria-labelledby={`${id}-title`} tabIndex={-1} onCancel={event => { event.preventDefault(); event.stopPropagation(); close(); }}
      onClick={event => {
        if (event.target !== event.currentTarget) return;
        const rect = event.currentTarget.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
      }}>
      <header className="help-heading">
        <CircleHelp size={20} aria-hidden="true"/>
        <h2 id={`${id}-title`}>{label}</h2>
        <button type="button" aria-label={t("도움말 닫기")} title={t("닫기")} onClick={close}><X size={20} aria-hidden="true"/></button>
      </header>
      <div className="help-content" tabIndex={0} role="region" aria-label={t("{label} 내용", {label})}>{children}</div>
    </dialog>, host)}
  </>;
}
