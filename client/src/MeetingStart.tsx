import React,{ReactNode,useId} from 'react';
import {Settings2,X} from 'lucide-react';
import {useT} from './i18n';

/** One optional title and the language choice, before the explicit capture action. */
export function MeetingStart({title,placeholder,disabled,connected,onTitle,onSetup,onStart,languages}:{title:string;placeholder?:string;disabled:boolean;connected:boolean;onTitle:(title:string)=>void;onSetup:()=>void;onStart?:()=>void;languages:ReactNode}){
 const {t}=useT();
 const help=useId(),heading=useId();
 return <section className="meeting-start" aria-labelledby={heading}>
  <header><span className="meeting-start-eyebrow">{t("새 회의")}</span><h1 id={heading}>{t("회의를 준비해볼까요?")}</h1><p>{t("제목은 비워 두어도 바로 시작할 수 있어요.")}</p></header>
  {!connected&&<div className="meeting-start-connect"><p>{t("집 Mac의 서버를 먼저 연결해 주세요.")}</p><button className="primary" onClick={onSetup}><Settings2 size={20} aria-hidden="true"/>{t("서버 설정")}</button></div>}
  <div className="meeting-start-title"><label htmlFor={help+'-title'}>{t("회의 제목")} <span>{t("선택")}</span></label><div className="meeting-start-title-field"><input id={help+'-title'} aria-label={t("회의 제목 (선택)")} aria-describedby={help} placeholder={placeholder||t("예: 제품 개발 회의")} maxLength={200} value={title} disabled={disabled} onChange={event=>onTitle(event.target.value)} onKeyDown={event=>{if(!event.nativeEvent.isComposing&&(event.metaKey||event.ctrlKey)&&event.key==='Enter'&&onStart){event.preventDefault();onStart();}}}/>{title&&!disabled&&<button type="button" className="meeting-start-title-clear" aria-label={t("제목 지우기")} title={t("제목 지우기")} onClick={()=>onTitle('')}><X size={16} aria-hidden="true"/></button>}</div><p id={help}>{t("제목을 적으면 인식·번역에 회의 문맥을 참고해요.")}</p></div>
  <section className="meeting-start-languages" aria-label={t("회의 언어")}><h2>{t("회의 언어")}</h2>{languages}</section>
 </section>;
}
