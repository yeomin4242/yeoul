import React,{useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {ArrowUp,Check,LoaderCircle,Sparkles,Square,X} from 'lucide-react';
import {invoke} from '@tauri-apps/api/core';
import {Select} from './ui/Select';
import {NotesDocument} from './NotesDocument';
import {archiveRequest} from './ArchiveControls';
import {t as translate,useT} from './i18n';
import type {MeetingDetail} from './MeetingLibrary';
interface Proposal {proposal_id:string;meeting_id:string;expected_revision:number;notes:string;language:'ko'|'en';expires_in_s:number}

export function NotesRevision({meeting,language,disabled,onBusy,onApplied,onReference,sourceEpoch=0}:{meeting:MeetingDetail;language:'ko'|'en';disabled:boolean;onBusy:(busy:boolean)=>void;onApplied:(meeting:MeetingDetail)=>void;onReference:(id:string)=>void;sourceEpoch?:number}){
 const {t}=useT();
 const [outputLanguage,setOutputLanguage]=useState(language);
 const [open,setOpen]=useState(false),[feedback,setFeedback]=useState(''),[proposal,setProposal]=useState<Proposal|null>(null),[working,setWorking]=useState<'generate'|'apply'|null>(null),[cancelling,setCancelling]=useState(false),[error,setError]=useState('');
 const title=useId(),dialog=useRef<HTMLDialogElement>(null),input=useRef<HTMLTextAreaElement>(null),opener=useRef<HTMLButtonElement>(null),preview=useRef<HTMLDivElement>(null);
 const alive=useRef(true),running=useRef<string|null>(null),cancelSent=useRef(false),currentProposal=useRef<Proposal|null>(null),epoch=useRef(0),busyCallback=useRef(onBusy),appliedCallback=useRef(onApplied);busyCallback.current=onBusy;appliedCallback.current=onApplied;currentProposal.current=proposal;
 const discard=(p:Proposal|null)=>{if(p)void archiveRequest('discard_notes_revision',{meeting_id:p.meeting_id,proposal_id:p.proposal_id}).catch(()=>{});};
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;epoch.current++;if(running.current)void invoke('cancel_notes',{requestId:running.current}).catch(()=>{});discard(currentProposal.current);busyCallback.current(false);};},[]);
 useEffect(()=>{if(currentProposal.current||running.current)setError(translate('회의 기록이 바뀌었습니다. 수정안을 다시 만들어 주세요.'));epoch.current++;if(running.current)void invoke('cancel_notes',{requestId:running.current}).catch(()=>{});running.current=null;discard(currentProposal.current);setProposal(null);setWorking(null);setCancelling(false);busyCallback.current(false);},[meeting.id,meeting.notes_revision,sourceEpoch]);
 useLayoutEffect(()=>{if(!open)return;const node=dialog.current;if(node&&!node.open)node.showModal();(proposal?preview.current:input.current)?.focus({preventScroll:true});return()=>{node?.close();};},[open]);
 useEffect(()=>{if(proposal&&open)preview.current?.focus({preventScroll:true});},[proposal]);
 const close=()=>{if(working==='apply')return;if(working==='generate')void cancel();setOpen(false);queueMicrotask(()=>opener.current?.focus({preventScroll:true}));};
 const cancel=async()=>{const id=running.current;if(!id||cancelSent.current)return;cancelSent.current=true;setCancelling(true);try{await invoke('cancel_notes',{requestId:id});}catch(cause){if(alive.current&&running.current===id){cancelSent.current=false;setError(String(cause));setCancelling(false);}}};
 const generate=async()=>{
  if(disabled||working||!feedback.trim())return;
  const task=++epoch.current,id=crypto.randomUUID();running.current=id;cancelSent.current=false;discard(proposal);setProposal(null);setError('');setWorking('generate');setCancelling(false);busyCallback.current(true);
  try{
   const result=await archiveRequest<Proposal>('revise_notes',{meeting_id:meeting.id,expected_revision:meeting.notes_revision,feedback:feedback.trim(),language:outputLanguage,request_id:id});
   if(!alive.current||task!==epoch.current||cancelSent.current){discard(result);return;}
   if(result.meeting_id!==meeting.id||result.expected_revision!==meeting.notes_revision||!result.proposal_id||typeof result.notes!=='string')throw new Error(translate('수정안의 회의·버전을 확인하지 못했습니다. 다시 요청해 주세요.'));
   setProposal(result);
  }catch(cause){if(alive.current&&task===epoch.current&&!cancelSent.current)setError(String(cause));}
  finally{if(alive.current&&task===epoch.current){running.current=null;setWorking(null);setCancelling(false);busyCallback.current(false);}}
 };
 const apply=async()=>{
  if(!proposal||disabled||working)return;
  const task=++epoch.current;setWorking('apply');setError('');busyCallback.current(true);
  try{const result=await archiveRequest<MeetingDetail>('apply_notes_revision',{meeting_id:meeting.id,proposal_id:proposal.proposal_id,expected_revision:proposal.expected_revision});
   if(result.id!==meeting.id||result.notes_revision!==proposal.expected_revision+1||result.notes!==proposal.notes)throw new Error(translate('적용 결과를 확인하지 못했습니다. 최신 회의록을 확인해 주세요.'));
   if(!alive.current||task!==epoch.current)return;currentProposal.current=null;setProposal(null);setOpen(false);appliedCallback.current(result);opener.current?.focus({preventScroll:true});
  }catch(cause){
   // A dropped acknowledgement must not cause a second write. Read to reconcile it.
   try{const current=await archiveRequest<MeetingDetail>('get',{meeting_id:meeting.id});if(alive.current&&task===epoch.current&&current?.id===meeting.id&&current.notes_revision===proposal.expected_revision+1&&current.notes===proposal.notes){currentProposal.current=null;setProposal(null);setOpen(false);appliedCallback.current(current);queueMicrotask(()=>opener.current?.focus({preventScroll:true}));return;}}catch{}
   if(alive.current&&task===epoch.current)setError(String(cause));
  }
  finally{if(alive.current&&task===epoch.current){setWorking(null);busyCallback.current(false);}}
 };
 const host=opener.current?.closest('.meeting-library')??document.body;
 return <><button ref={opener} type="button" title={t("요청으로 회의록 수정")} aria-label={t("AI로 회의록 수정")} aria-haspopup="dialog" disabled={disabled} onClick={()=>{setError('');setOpen(true);}}><Sparkles size={18} aria-hidden="true"/><span>{t("AI 수정")}</span></button>
 {open&&createPortal(<dialog ref={dialog} className="notes-revision-dialog" aria-labelledby={title} onCancel={event=>{event.preventDefault();event.stopPropagation();close();}} onClick={event=>{if(event.target!==event.currentTarget||working==='apply')return;const rect=event.currentTarget.getBoundingClientRect();if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)close();}} onKeyDown={event=>{if(event.key==='Escape'){if(event.nativeEvent.isComposing){event.preventDefault();event.stopPropagation();return;}event.stopPropagation();}}}>
 <header><h2 id={title}>{t("AI 수정")}</h2><button type="button" title={t("수정 닫기")} aria-label={t("수정 닫기")} disabled={working==='apply'} onClick={close}><X size={20} aria-hidden="true"/></button></header>
 <form onSubmit={event=>{event.preventDefault();void generate();}}><label><span className="sr-only">{t("회의록 수정 요청")}</span><textarea ref={input} aria-label={t("회의록 수정 요청")} placeholder={t("예: 할 일 중심으로 짧게 정리해줘")} maxLength={1000} value={feedback} disabled={Boolean(working)} onChange={event=>{discard(proposal);setProposal(null);setFeedback(event.target.value);setError('');}} onKeyDown={event=>{if((event.metaKey||event.ctrlKey)&&event.key==='Enter'&&!event.nativeEvent.isComposing){event.preventDefault();void generate();}}}/></label>
 <div className="revision-actions"><Select aria-label={t("수정안 작성 언어")} disabled={Boolean(working)} value={outputLanguage} onChange={event=>{discard(proposal);setProposal(null);setOutputLanguage(event.target.value as "ko"|"en");}}><option value="ko">{t("한국어")}</option><option value="en">English</option></Select>{feedback.length>0&&<span className={`prompt-char-count${feedback.length>=900?' near-limit':''}`} aria-hidden="true">{feedback.length} / 1000</span>}{working&&<span className="revision-status" role="status"><LoaderCircle size={16} className="busy-icon" aria-hidden="true"/><span>{working==='generate'?t('수정안 생성 중'):t('수정안 적용 중')}</span></span>}{!working&&<span className="sr-only" role="status"/>}{working==='generate'?<button type="button" title={t("수정 생성 취소")} aria-label={t("수정 생성 취소")} disabled={cancelling} onClick={()=>void cancel()}><Square size={20} aria-hidden="true"/></button>:<button title={t("수정안 만들기 · ⌘/Ctrl Enter")} aria-label={t("수정안 만들기")} aria-keyshortcuts="Meta+Enter Control+Enter" disabled={disabled||Boolean(working)||!feedback.trim()}><ArrowUp size={20} aria-hidden="true"/></button>}</div></form>
 {error&&<p role="alert" className="form-error">{error}</p>}
 {proposal&&<><div ref={preview} tabIndex={-1} className="revision-preview" lang={proposal.language} role="region" aria-label={t("수정안 미리보기")}><NotesDocument text={proposal.notes} onReference={id=>{setOpen(false);onReference(id);}} availableReferences={new Set([...meeting.captions.map(c=>c.id),...(meeting.snapshots??[]).map(s=>s.id),...(meeting.annotations?.raw_notes?.trim()?['N000001']:[])])}/></div><footer><button type="button" disabled={Boolean(working)} onClick={()=>{discard(proposal);setProposal(null);input.current?.focus();}}>{t("버리기")}</button><button type="button" className="primary" disabled={disabled||Boolean(working)} onClick={()=>void apply()}><Check size={20} aria-hidden="true"/>{t("적용")}</button></footer><p className="sr-only">{t("적용하면 기존 정리본을 이력에 보관합니다. 근거 아이콘으로 원문을 확인할 수 있습니다.")}</p></>}
 </dialog>,host)}
 </>;
}
