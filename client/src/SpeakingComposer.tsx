import type {ToolPanel} from "./MeetingWorkbench";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {Select} from "./ui/Select";
import React,{useEffect,useRef,useState} from 'react';
import {ArrowLeftRight,ArrowRight,Check,Copy,Languages,LoaderCircle,Square,Trash2} from 'lucide-react';
import {invoke} from '@tauri-apps/api/core';
import {listen} from '@tauri-apps/api/event';
import {translationTarget} from './languages';
import {useT} from './i18n';

const names:Record<string,string>={ko:'한국어',en:'English',ru:'Русский',vi:'Tiếng Việt',km:'ខ្មែរ',bn:'বাংলা'};
const key='yeoul-speaking-draft';
interface Result {request_id:string;status:string;text:string}
interface Progress {request_id:string;phase:string;text:string}
function recovered(){try{const value=JSON.parse(localStorage.getItem(key)??'null');return value&&typeof value.text==='string'&&value.text.length<=1000&&typeof value.source==='string'?value:null;}catch{return null;}}
export function SpeakingComposer({languages,primary,fallback,sessionId,disabled,panel}:{panel?:ToolPanel;languages:string[];primary?:string|null;fallback?:string|null;sessionId?:string|null;disabled:boolean}){
 const {t}=useT();
 const [draft,setDraft]=useState<string>(()=>recovered()?.text??''),[source,setSource]=useState<string>(()=>{const saved=recovered()?.source;return languages.includes(saved)?saved:languages[0];});
 const target=translationTarget(source,languages,primary,fallback);
 const [open,setOpen]=useState(false),[working,setWorking]=useState(false),[phase,setPhase]=useState(''),[translation,setTranslation]=useState(''),[status,setStatus]=useState(''),[error,setError]=useState('');
 const running=useRef<string|null>(null),alive=useRef(true),summary=useRef<HTMLElement>(null);
 const cancelPending=()=>{const id=running.current;running.current=null;if(id)void invoke('cancel_composer',{requestId:id}).catch(()=>{});};
 const invalidate=()=>{cancelPending();setWorking(false);setTranslation('');setPhase('');setStatus('');setError('');};
 useEffect(()=>{alive.current=true;const subscription=listen<Progress>('compose-state',event=>{const p=event.payload;if(!alive.current||p.request_id!==running.current)return;if(!['waiting','translating'].includes(p.phase))return;setPhase(p.phase);setTranslation(typeof p.text==='string'?p.text:'');}).catch(()=>{if(alive.current)setError('번역 상태를 확인하지 못했습니다. 결과가 도착하지 않으면 다시 시도해 주세요.');return()=>{};});return()=>{alive.current=false;cancelPending();void subscription.then(stop=>stop());};},[]);
 useEffect(()=>{invalidate();if(!languages.includes(source))setSource(languages[0]);},[languages.join(','),sessionId,disabled,target]);
 useEffect(()=>{try{if(draft)localStorage.setItem(key,JSON.stringify({source,text:draft}));else localStorage.removeItem(key);}catch{setError('초안을 이 Mac에 기억하지 못했습니다. 닫기 전에 원문을 복사해 주세요.');}},[draft,source]);
 const translate=async()=>{
  if(disabled||working||!draft.trim()||!target)return;
  invalidate();const id=crypto.randomUUID();running.current=id;setWorking(true);setPhase('waiting');
  try{
   const result=await invoke<Result>('compose_translation',{request:{request_id:id,text:draft,source,target,session_id:sessionId??null}});
   if(!alive.current||running.current!==id)return;
   if(result?.request_id!==id)throw new Error(t('발언 준비 응답 번호가 다릅니다. 다시 번역해 주세요.'));
   setTranslation(result.text??'');setPhase(result.status);
   setStatus(result.status==='done'?'번역 완료':result.status==='truncated'?'번역이 길이 제한에 도달했습니다. 원문을 줄여 다시 번역해 주세요.':result.status==='busy'?'자막 처리가 계속되어 번역 대기를 마쳤습니다. 다시 시도해 주세요.':result.status==='session_changed'?'회의 연결이 바뀌었습니다. 다시 번역해 주세요.':result.status==='empty'?'번역 결과가 없습니다. 다시 시도해 주세요.':'발언 준비 번역을 취소했습니다.');
  }catch(cause){if(alive.current&&running.current===id){setTranslation('');setPhase('');setError(String(cause));}}
  finally{if(alive.current&&running.current===id){running.current=null;setWorking(false);}}
 };
 const copy=async(text:string)=>{try{await invoke('copy_notes',{text});setStatus('복사됨');}catch(cause){setError(String(cause));}};
 useEffect(()=>{if(panel&&!panel.open)invalidate();},[panel?.open]);
 return <details className="speaking-composer" open={panel?.open??open} onToggle={event=>{const expanded=event.currentTarget.open;setOpen(expanded);if(!expanded&&running.current){invalidate();setStatus('발언 준비 번역을 취소했습니다.');}}} onKeyDown={event=>{if(event.key==='Escape'&&!event.nativeEvent.isComposing){event.preventDefault();event.stopPropagation();setOpen(false);invalidate();if(panel)panel.onClose();else summary.current?.focus();}}}>
  <summary ref={summary} hidden={Boolean(panel)}>{t('발언 준비')}</summary>
  <div className="composer-body">
   <p id="composer-help" className="sr-only">{t('원문 초안은 이 Mac에 기억합니다. 번역은 회의 전사·회의록에 넣지 않습니다.')}</p>
   <div className="composer-language-pair"><label><span className="sr-only">{t('입력 언어')}</span><Select aria-label={t("발언 준비 입력 언어")} value={source} onChange={event=>{invalidate();setSource(event.target.value);}}>{languages.map(language=><option key={language} value={language}>{names[language]}</option>)}</Select></label>{target&&languages.includes(target)?<button type="button" className="composer-swap" title={t("입력·번역 언어 바꾸기")} aria-label={t("입력·번역 언어 바꾸기")} onClick={()=>{invalidate();setSource(target);}}><ArrowLeftRight size={18} aria-hidden="true"/></button>:<ArrowRight size={20} aria-hidden="true"/>}<span title={t("번역 언어")} lang={target}>{target?names[target]:t("전사만")}</span></div>
   <label><span className="sr-only">{t('말할 내용')}</span><textarea placeholder={t("말할 내용")} aria-label={t("발언 준비 원문")} aria-describedby="composer-help" lang={source} maxLength={1000} value={draft} onChange={event=>{invalidate();setDraft(event.target.value);}} onKeyDown={event=>{if((event.ctrlKey||event.metaKey)&&event.key==='Enter'&&!event.nativeEvent.isComposing){event.preventDefault();void translate();}}}/></label>
   <div className="composer-actions"><button className="primary" title={t("번역 · ⌘/Ctrl Enter")} aria-label={t("번역")} aria-keyshortcuts="Meta+Enter Control+Enter" disabled={disabled||working||!draft.trim()||!target} onClick={()=>void translate()}><Languages size={20} aria-hidden="true"/></button>{working&&<button title={t("발언 번역 취소")} aria-label={t("발언 번역 취소")} onClick={()=>{invalidate();setStatus('발언 준비 번역을 취소했습니다.');}}><Square size={20} aria-hidden="true"/></button>}<button title={t("원문 복사")} aria-label={t("원문 복사")} disabled={!draft} onClick={()=>void copy(draft)}><Copy size={20} aria-hidden="true"/></button><button title={t("초안 지우기")} aria-label={t("초안 지우기")} disabled={!draft} onClick={()=>{invalidate();setDraft('');}}><Trash2 size={20} aria-hidden="true"/></button>{draft.length>0&&<span className="composer-char-count" aria-hidden="true">{draft.length} / 1000</span>}</div>
   {translation&&<section aria-label={t("발언 준비 번역 초안")}><p className="composer-translation" lang={target}>{translation}</p><button title={t("번역 복사")} aria-label={t("번역 복사")} disabled={working||phase!=='done'} onClick={()=>void copy(translation)}><Copy size={20} aria-hidden="true"/></button></section>}
   {(working||status)&&<p role="status" className="composer-feedback">{working?<><LoaderCircle size={16} className="busy-icon" aria-hidden="true"/><span>{phase==='waiting'?t('번역 대기 중'):t('번역 중…')}</span></>:['번역 완료','복사됨'].includes(status)?<><Check size={16} aria-hidden="true"/><span>{t(status)}</span></>:t(status)}</p>}
   {error&&<p role="alert">{t(error)}</p>}
   <HelpDisclosure label={t("사용 안내")}><p>{t('입력을 고치거나 언어·회의 연결이 바뀌면 이전 번역을 취소합니다. 확인한 번역은 직접 말해 주세요. 초안은 이 Mac에 기억하며 회의록에 넣지 않습니다.')}</p></HelpDisclosure>
  </div>
 </details>;
}
