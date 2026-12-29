import type {ToolPanel} from "./MeetingWorkbench";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {Select} from "./ui/Select";
import React,{useEffect,useRef,useState} from "react";
import {AudioLines,Bookmark,Check,Copy,LoaderCircle,Pencil,Save,Merge,Trash2,Undo2,Users} from "lucide-react";
import {invoke} from "@tauri-apps/api/core";
import {AnnotationOperation,AnnotationScope,AnnotationState,annotatedSpeaker,speakerRoot} from "./annotations";
import {useT} from "./i18n";
export interface VoiceProfile {id:string;name:string;sample_count:number;created_at:number;updated_at:number}
export interface AnnotationCaption {key:string;parentKey?:string;number?:number|null;status?:string;text:string;time:string}
export type ChangeAnnotations=(operation:AnnotationOperation)=>Promise<AnnotationState>;
function PersonalMemo({scope,state,update,disabled,readOnly=false}:{readOnly?:boolean;scope:AnnotationScope;state:AnnotationState;update:ChangeAnnotations;disabled:boolean}){
 const {t}=useT();
 const storageKey=`yeoul-memo-recovery:${scope.key}`;
 const [draft,setDraft]=useState(()=>{try{return scope.persistent?localStorage.getItem(storageKey)??state.raw_notes:state.raw_notes;}catch{return state.raw_notes;}});
 const [status,setStatus]=useState(""),[error,setError]=useState("");const draftRef=useRef(draft),savedRef=useRef(state.raw_notes),busy=useRef(false),alive=useRef(true),latestUpdate=useRef(update);draftRef.current=draft;latestUpdate.current=update;
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
 useEffect(()=>{
  if(draftRef.current===savedRef.current){setDraft(state.raw_notes);draftRef.current=state.raw_notes;}
  savedRef.current=state.raw_notes;
 },[state.raw_notes]);
 useEffect(()=>{
  if(!scope.persistent)return;
  try{if(draft===state.raw_notes)localStorage.removeItem(storageKey);else localStorage.setItem(storageKey,draft);}catch{setError("이 Mac에 복구용 초안을 남기지 못했습니다. 메모를 복사해 보관해 주세요.");}
 },[draft,state.raw_notes,storageKey,scope.persistent]);
 const save=async()=>{
  if(busy.current||draftRef.current===savedRef.current||disabled)return;
  const text=draftRef.current;busy.current=true;setStatus("저장 중…");setError("");
  try{const result=await latestUpdate.current({type:"save_raw_notes",text});savedRef.current=result.raw_notes;if(alive.current)setStatus(scope.persistent?"서버에 저장됨":"이번 회의에 보관됨");}
  catch(cause){if(alive.current){setError(t("저장하지 못했습니다. 작성한 메모는 유지됩니다. {cause}",{cause:String(cause)}));setStatus("");}}
  finally{busy.current=false;}
 };
 useEffect(()=>{if(draft===state.raw_notes||error||disabled)return;const timer=setTimeout(()=>void save(),800);return()=>clearTimeout(timer);},[draft,state.raw_notes,disabled,error]);
 const statusLabel=status?t(status):"";
 return <section className="personal-memo" aria-label={t("개인 메모")}><label><span className="sr-only">{t("내 메모")}</span><textarea aria-label={t("개인 메모")} maxLength={50000} value={draft} readOnly={readOnly} onChange={event=>{setDraft(event.target.value);setError("");setStatus("저장 대기");}} onKeyDown={event=>{if((event.metaKey||event.ctrlKey)&&event.key.toLowerCase()==="s"&&!event.nativeEvent.isComposing){event.preventDefault();void save();}}} placeholder={t("메모를 입력하세요")}/></label>
 
 <div className="annotation-actions memo-actions"><span className="memo-save-state" role="status" title={statusLabel||t("자동 저장")}>{status&&<>{status==="저장 중…"?<LoaderCircle size={16} className="busy-icon" aria-hidden="true"/>:status==="저장 대기"?<Pencil size={16} aria-hidden="true"/>:<Check size={16} aria-hidden="true"/>}<span>{statusLabel}</span></>}</span>{draft!==state.raw_notes&&<button title={t("지금 저장 · ⌘S")} aria-label={t("지금 저장")} disabled={disabled} onClick={()=>void save()}><Save size={20} aria-hidden="true"/></button>}<button title={status==="메모 복사됨"?t("메모 복사됨"):t("메모 복사")} aria-label={t("메모 복사")} data-copied={status==="메모 복사됨"?"true":undefined} onClick={()=>void invoke("copy_notes",{text:draft}).then(()=>setStatus("메모 복사됨")).catch(cause=>setError(String(cause)))}>{status==="메모 복사됨"?<Check size={20} aria-hidden="true"/>:<Copy size={20} aria-hidden="true"/>}</button></div>
 <HelpDisclosure label={t("메모 안내")}><p>{scope.persistent?t("자동 저장합니다. 저장 전 초안은 이 Mac에 복구용으로 남습니다."):t("서버 기록을 끈 회의입니다. 메모는 이번 회의 동안만 보관되므로 종료 전에 복사하세요.")} {t("메모는 실제 발언과 구분해 회의록에 반영합니다.")}</p></HelpDisclosure>
 {error&&<p role="alert" className="annotation-error">{t(error)}</p>}</section>;
}
function SpeakerRow({number,state,update,disabled,canEnroll,enrolling,onEnroll}:{number:number;state:AnnotationState;update:ChangeAnnotations;disabled:boolean;canEnroll?:boolean;enrolling?:boolean;onEnroll?:(speakerId:number,name:string)=>void}){
 const {t}=useT();
 const [name,setName]=useState(state.aliases[String(number)]??"");useEffect(()=>setName(state.aliases[String(number)]??""),[state.aliases,number]);
 return <form className="speaker-name-row" onSubmit={event=>{event.preventDefault();if(disabled||name===(state.aliases[String(number)]??""))return;void update({type:"rename_speaker",speaker_id:number,name}).catch(()=>{});}}><label>{t("화자 {number}",{number})}<input aria-label={t("화자 {number} 이름",{number})} maxLength={80} value={name} readOnly={disabled} aria-disabled={disabled||undefined} placeholder={t("이름 또는 별칭")} onChange={event=>setName(event.target.value)}/></label><button title={t("이름 저장")} aria-label={t("화자 {number} 이름 저장",{number})} disabled={disabled||name===(state.aliases[String(number)]??"")}><Check size={20} aria-hidden="true"/></button>{canEnroll&&onEnroll&&<button type="button" className="speaker-enroll-button" title={t("이 화자의 목소리를 기억해 다음 회의부터 자동으로 이름을 연결합니다")} aria-label={t("화자 {number} 목소리 기억",{number})} disabled={disabled||enrolling||!name.trim()} onClick={()=>onEnroll(number,name.trim())}>{enrolling?<LoaderCircle size={16} className="busy-icon" aria-hidden="true"/>:<AudioLines size={16} aria-hidden="true"/>}<span>{t("목소리 기억")}</span></button>}</form>;
}
export function MeetingTools({scope,state,captions,update,disabled=false,error,onJump,openRequest,readOnly=false,panel,canEnrollVoice=false,onAnnotationsSynced}:{panel?:ToolPanel;readOnly?:boolean;canEnrollVoice?:boolean;onAnnotationsSynced?:(next:AnnotationState)=>void;openRequest?:{tab:string;sequence:number;speakerNumber?:number};scope:AnnotationScope;state:AnnotationState;captions:AnnotationCaption[];update:ChangeAnnotations;disabled?:boolean;error?:string;onJump:(key:string)=>void}){
 const {t}=useT();
 const toolsRoot=useRef<HTMLDivElement>(null);
 const [tab,setTab]=useState("memo"),[from,setFrom]=useState(""),[into,setInto]=useState("");
 const [profiles,setProfiles]=useState<VoiceProfile[]>([]),[voiceBusy,setVoiceBusy]=useState<number|string|null>(null),[voiceNotice,setVoiceNotice]=useState(""),[voiceError,setVoiceError]=useState("");
 const mergeForm=useRef<HTMLFormElement>(null),undoButton=useRef<HTMLButtonElement>(null),aliveRef=useRef(true);
 useEffect(()=>{aliveRef.current=true;return()=>{aliveRef.current=false;};},[]);
 useEffect(()=>{
  if(tab!=="speakers"||!scope.persistent)return;
  let active=true;
  void invoke<VoiceProfile[]>("library_request",{request:{op:"voice_profiles"}})
   .then(list=>{if(active&&aliveRef.current&&Array.isArray(list))setProfiles(list);})
   .catch(()=>{});
  return()=>{active=false;};
 },[tab,scope.persistent,scope.meetingId]);
 const enrollVoice=async(speakerId:number,name:string)=>{
  if(!scope.meetingId||disabled||voiceBusy!=null)return;
  setVoiceBusy(speakerId);setVoiceError("");setVoiceNotice("");
  try{
   const result=await invoke<{profile:VoiceProfile;profiles:VoiceProfile[];annotations?:AnnotationState}>("library_request",{request:{op:"enroll_voice_profile",meeting_id:scope.meetingId,speaker_id:speakerId,name}});
   if(!aliveRef.current)return;
   if(Array.isArray(result?.profiles))setProfiles(result.profiles);
   if(result?.annotations&&typeof result.annotations.revision==="number")onAnnotationsSynced?.(result.annotations);
   setVoiceNotice(t("‘{name}’ 목소리를 기억했습니다. 다음 회의부터 자동으로 매칭됩니다.",{name}));
  }catch(cause){if(aliveRef.current)setVoiceError(String(cause));}
  finally{if(aliveRef.current)setVoiceBusy(null);}
 };
 const deleteVoiceProfile=async(profileId:string,name:string)=>{
  if(disabled||voiceBusy!=null)return;
  setVoiceBusy(profileId);setVoiceError("");setVoiceNotice("");
  try{
   const list=await invoke<VoiceProfile[]>("library_request",{request:{op:"delete_voice_profile",profile_id:profileId}});
   if(aliveRef.current&&Array.isArray(list)){setProfiles(list);setVoiceNotice(t("‘{name}’ 기억된 목소리를 삭제했습니다.",{name}));}
  }catch(cause){if(aliveRef.current)setVoiceError(String(cause));}
  finally{if(aliveRef.current)setVoiceBusy(null);}
 };
 const returnAction=useRef<'merge'|'undo'|null>(null),[focusRequest,setFocusRequest]=useState(0);
 const requestReturn=(action:'merge'|'undo')=>{returnAction.current=action;setFocusRequest(value=>value+1);};
 useEffect(()=>{
  if(disabled||!returnAction.current)return;
  const action=returnAction.current;returnAction.current=null;
  const root=toolsRoot.current,active=document.activeElement;
  if(!root)return;
  const origin=action==='merge'?mergeForm.current:undoButton.current;
  if(active!==document.body&&active!==root&&active!==root.closest('[role="dialog"]')&&!origin?.contains(active))return;
  const target=(action==='undo'?undoButton.current:mergeForm.current?.querySelector<HTMLSelectElement>('select'))
   ??root.querySelector<HTMLInputElement>(`section[aria-label="${t("화자 관리")}"] input`)
   ??root.querySelector<HTMLButtonElement>('.annotation-tabs button[aria-pressed="true"]');
  target?.focus({preventScroll:true});
 },[disabled,focusRequest]);
 useEffect(()=>{if(!openRequest||(panel&&!panel.open))return;setTab(openRequest.tab);const details=toolsRoot.current?.querySelector("details");if(details)details.open=true;
  const timer=window.setTimeout(()=>{const number=openRequest.speakerNumber;const exact=Number.isInteger(number)&&number!>0?toolsRoot.current?.querySelector<HTMLElement>(`input[aria-label="${t("화자 {number} 이름",{number:number!})}"]`):null;const target=exact??toolsRoot.current?.querySelector<HTMLElement>(openRequest.tab==="memo"?"textarea":"input");target?.scrollIntoView?.({block:"center"});target?.focus();},0);return()=>window.clearTimeout(timer);
 },[openRequest?.sequence,panel?.open]);
 const Sections=panel?"div":"details";
 const numbers=[...new Set([...captions.map(c=>speakerRoot(c.number,state)),...Object.values(state.overrides).map(id=>speakerRoot(id,state))].filter((id):id is number=>id!=null))].sort((a,b)=>a-b);
 return <div className="meeting-tools" ref={toolsRoot} onKeyDown={event=>{if(panel&&event.key==="Escape"&&!event.nativeEvent.isComposing){event.preventDefault();event.stopPropagation();panel.onClose();}}}><Sections className="meeting-tools-sections">{!panel&&<summary title={t("메모·화자·중요 표시")} aria-label={t("메모·화자·중요 표시")}><Pencil size={20} aria-hidden="true"/><span>{t("메모·화자·중요 표시")}</span></summary>}<div className="meeting-tools-body">
 <div className="annotation-tabs" role="group" aria-label={t("회의 도구")}><button title={t("내 메모")} aria-label={t("내 메모")} aria-pressed={tab==="memo"} onClick={()=>setTab("memo")}><Pencil size={20} aria-hidden="true"/><span>{t("메모")}</span></button><button title={t("화자 관리")} aria-label={t("화자 관리")} aria-pressed={tab==="speakers"} onClick={()=>setTab("speakers")}><Users size={20} aria-hidden="true"/><span>{t("화자")}</span></button><button title={t("중요 표시")} aria-label={t("중요 표시 ({count})",{count:state.bookmarks.length})} aria-pressed={tab==="marks"} onClick={()=>setTab("marks")}><Bookmark size={20} aria-hidden="true"/><span>{t("중요")}</span>{state.bookmarks.length>0&&<span aria-hidden="true">{state.bookmarks.length}</span>}</button></div>
 <div hidden={tab!=="memo"}><PersonalMemo key={scope.key} scope={scope} state={state} update={update} disabled={disabled} readOnly={readOnly}/></div>
 {tab==="speakers"&&<section aria-label={t("화자 관리")}><HelpDisclosure label={t("화자 수정 안내")}><p>{t("이름은 별칭입니다. 같은 사람이 여러 번호로 잡히면 합칠 수 있습니다. 변경은 회의록을 다시 정리할 때 반영합니다.")}</p></HelpDisclosure>{numbers.map(number=><SpeakerRow key={number} number={number} state={state} update={update} disabled={disabled} canEnroll={canEnrollVoice&&Boolean(scope.meetingId)} enrolling={voiceBusy===number} onEnroll={(id,label)=>void enrollVoice(id,label)}/>)}{!numbers.length&&<p>{t("아직 확인된 화자가 없습니다.")}</p>}
 {voiceNotice&&<p role="status" className="voice-profile-notice"><Check size={14} aria-hidden="true"/><span>{voiceNotice}</span></p>}
 {voiceError&&<p role="alert" className="annotation-error">{voiceError}</p>}
 {numbers.length>1&&<form ref={mergeForm} className="speaker-merge" onSubmit={event=>{event.preventDefault();if(disabled||!from||!into||from===into)return;void update({type:"merge_speaker",from_id:Number(from),into_id:Number(into)}).then(()=>{setFrom("");setInto("");}).finally(()=>requestReturn("merge")).catch(()=>{});}}><label>{t("합칠 화자")}<Select aria-label={t("합칠 화자")} value={from} onChange={event=>setFrom(event.target.value)} disabled={disabled}><option value="">{t("선택")}</option>{numbers.map(n=><option key={n} value={n}>{t("화자 {number}",{number:n})}</option>)}</Select></label><label>{t("남길 화자")}<Select aria-label={t("남길 화자")} value={into} onChange={event=>setInto(event.target.value)} disabled={disabled}><option value="">{t("선택")}</option>{numbers.map(n=><option key={n} value={n}>{t("화자 {number}",{number:n})}</option>)}</Select></label><button title={t("선택한 화자 합치기")} aria-label={t("선택한 화자 합치기")} disabled={disabled||!from||!into||from===into}><Merge size={18} aria-hidden="true"/><span>{t("합치기")}</span></button></form>}
 {scope.persistent&&profiles.length>0&&<div className="voice-profiles-list" aria-label={t("기억된 목소리 목록")}><h4>{t("기억된 목소리 ({count}명)",{count:profiles.length})}</h4><ul>{profiles.map(profile=><li key={profile.id}><div><strong>{profile.name}</strong><small>{t("음성 샘플 {count}개",{count:profile.sample_count})}</small></div><button type="button" title={t("{name} 목소리 삭제",{name:profile.name})} aria-label={t("{name} 목소리 삭제",{name:profile.name})} disabled={disabled||voiceBusy!=null} onClick={()=>void deleteVoiceProfile(profile.id,profile.name)}><Trash2 size={15} aria-hidden="true"/></button></li>)}</ul></div>}</section>}
 {tab==="marks"&&<section aria-label={t("중요 순간")}>{captions.filter(c=>state.bookmarks.includes(c.key)||Boolean(c.parentKey&&c.key===c.parentKey+".part.0"&&state.bookmarks.includes(c.parentKey))).map(c=><button className="bookmark-link" key={c.key} onClick={()=>onJump(c.key)}><Bookmark size={16}/><span>{c.time} · {annotatedSpeaker(c.key,c.number,c.status,state,c.parentKey).label}<br/>{c.text||t("인식 중인 발화")}</span></button>)}{!state.bookmarks.length&&<p>{t("중요 표시가 없습니다.")}</p>}</section>}
 {state.can_undo&&<button ref={undoButton} className="annotation-undo" title={state.last_change?t("되돌리기 · {change}",{change:state.last_change}):t("이전 변경 되돌리기")} aria-label={t("이전 변경 되돌리기")} disabled={disabled} onClick={()=>{if(!disabled)void update({type:"undo"}).finally(()=>requestReturn("undo")).catch(()=>{});}}><Undo2 size={18} aria-hidden="true"/><span>{t("되돌리기")}</span></button>}
 </div></Sections>{error&&<p role="alert" className="annotation-error">{error}</p>}</div>;
}
export function CaptionAnnotationControls({caption,state,numbers,update,disabled=false}:{caption:AnnotationCaption;state:AnnotationState;numbers:number[];update:ChangeAnnotations;disabled?:boolean}){
 const {t}=useT();
 const [editing,setEditing]=useState(false);const markKey=state.bookmarks.includes(caption.key)?caption.key:caption.parentKey&&caption.key===caption.parentKey+".part.0"&&state.bookmarks.includes(caption.parentKey)?caption.parentKey:caption.key;const inherits=Boolean(caption.parentKey&&Object.prototype.hasOwnProperty.call(state.overrides,caption.parentKey));const manual=Object.prototype.hasOwnProperty.call(state.overrides,caption.key);const value=manual?state.overrides[caption.key]??"unknown":"automatic";
 return <div className="caption-annotation-controls"><button aria-label={t("{time} 자막 중요 표시",{time:caption.time})} aria-pressed={state.bookmarks.includes(markKey)} disabled={disabled} onClick={()=>void update({type:"bookmark",caption_key:markKey,enabled:!state.bookmarks.includes(markKey)}).catch(()=>{})}><Bookmark size={16}/></button><button aria-label={t("{time} 자막 화자 수정",{time:caption.time})} aria-expanded={editing} disabled={disabled} onClick={()=>setEditing(!editing)}><Pencil size={16}/>{manual?<Check size={14}/>:null}</button>
 {editing&&<label>{t("이 발화의 화자")}<Select aria-label={t("{time} 발화 화자",{time:caption.time})} value={String(value)} disabled={disabled} onChange={event=>{const selected=event.target.value;void update({type:"assign_caption",caption_key:caption.key,...(selected==="automatic"?{automatic:true}:{speaker_id:selected==="unknown"?null:Number(selected)})}).catch(()=>{});}}><option value="automatic">{inherits?t("문단 설정 따르기"):t("자동 추정으로")}</option><option value="unknown">{t("미확인으로")}</option>{numbers.map(n=><option key={n} value={n}>{annotatedSpeaker("",n,"matched",state).label}</option>)}</Select></label>}</div>;
}
