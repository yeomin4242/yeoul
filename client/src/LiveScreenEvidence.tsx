import {ScreenImage} from "./ScreenImage";
import React,{useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {invoke} from './api';
import {X} from 'lucide-react';
import {useDialogFocus} from './accessibility';
import type {QuestionSource} from './MeetingQuestions';
import {useT} from './i18n';
interface Screen {id:string;jpeg_base64:string;ocr_text:string;app_name:string;window_title:string;elapsed_ms:number;width?:number;height?:number}
export function LiveScreenEvidence({source,onClose}:{source:QuestionSource;onClose:()=>void}){
 const {t}=useT();
 const root=useRef<HTMLElement>(null),[image,setImage]=useState<Screen|null>(null),[error,setError]=useState(''),[attempt,setAttempt]=useState(0);
 useDialogFocus(root,true,onClose);
 useEffect(()=>{let alive=true;setImage(null);setError('');
  void invoke<Screen>('library_request',{request:{op:'get_snapshot',meeting_id:source.meeting_id,snapshot_id:source.reference}}).then(result=>{
   if(!alive)return;
   if(result?.id!==source.reference||typeof result.jpeg_base64!=='string'||!result.jpeg_base64||result.jpeg_base64.length>700000||!/^[A-Za-z0-9+/]+={0,2}$/.test(result.jpeg_base64)||typeof result.ocr_text!=='string'||!result.ocr_text.includes(source.quote))throw new Error(t('인용과 같은 저장 화면을 확인하지 못했습니다.'));
   setImage(result);
  }).catch(cause=>{if(alive)setError(String(cause));});
  return()=>{alive=false;};
 },[source.meeting_id,source.reference,source.quote,attempt]);
 return createPortal(<div className="modal-backdrop" onClick={event=>{if(event.target===event.currentTarget)onClose();}}><section ref={root} role="dialog" aria-modal="true" aria-label={t("화면 근거 {reference}",{reference:source.reference})} className="live-screen-evidence">
  <div className="live-screen-heading"><strong>{t("화면 {reference}",{reference:source.reference})}</strong><button aria-label={t("화면 근거 닫기")} onClick={onClose}><X size={20} aria-hidden="true"/></button></div>
  <blockquote>{source.quote}</blockquote>
  {error?<div role="alert"><p>{t(error)}</p><button onClick={()=>setAttempt(value=>value+1)}>{t("다시 불러오기")}</button></div>:!image?<p role="status">{t("화면 불러오는 중…")}</p>:<><p className="library-meta">{image.app_name} · {image.window_title}</p><ScreenImage key={image.id} src={`data:image/jpeg;base64,${image.jpeg_base64}`} alt={t("저장된 공유 화면 {id}",{id:image.id})} width={image.width} height={image.height} onError={()=>{setImage(null);setError('저장 화면을 표시하지 못했습니다. 다시 불러와 주세요.');}}/><details><summary tabIndex={0}>{t("화면에서 읽은 글자")}</summary><p className="screen-ocr-text">{image.ocr_text}</p></details></>}
  <p className="library-help">{t("화면 글자는 참고 자료이며, 발언이나 합의의 근거와 구분합니다.")}</p>
 </section></div>,document.querySelector('main.window')??document.body);
}
