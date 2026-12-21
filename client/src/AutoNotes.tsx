import {Check,Clock,LoaderCircle,NotebookPen,RotateCcw,Square,TriangleAlert,X} from "lucide-react";
import React,{useEffect,useLayoutEffect,useRef,useState} from "react";
import {invoke} from "./api";
import {t as translate,useT} from "./i18n";
export interface AutoNotesStatus {state:"off"|"awaiting"|"queued"|"running"|"completed"|"failed"|"cancelled"|"skipped";language:"ko"|"en";error:string;updated_at:number;revision:number}
const labelKeys:Record<AutoNotesStatus["state"],string>={off:"자동 정리 꺼짐",awaiting:"회의 종료 후 자동 정리 예정",queued:"자동 정리 대기 중 · 실시간 자막 우선",running:"자동으로 회의록을 정리하고 있습니다…",completed:"자동 정리 완료",failed:"자동 정리에 실패했습니다",cancelled:"자동 정리 취소됨",skipped:"자동 정리를 건너뛰었습니다"};
export function AutoNotesPanel({meetingId,initial,onCompleted,onRead,canRetry=true,disabled=false}:{meetingId:string;initial?:AutoNotesStatus|null;onCompleted:()=>void;onRead?:()=>void;canRetry?:boolean;disabled?:boolean}){
 const {t}=useT();
 const [status,setStatus]=useState(initial),[error,setError]=useState(""),[busy,setBusy]=useState(false),[poll,setPoll]=useState(0);
 const root=useRef<HTMLElement>(null),returnFocus=useRef(false);
 const alive=useRef(true),commandEpoch=useRef(0);
 const current=useRef(status),epoch=useRef(0),complete=useRef(onCompleted);current.current=status;complete.current=onCompleted;
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;++epoch.current;++commandEpoch.current;};},[]);
 const receive=(next:AutoNotesStatus|null)=>{if(next===null){current.current=null;setStatus(null);return;}if(next&&(!current.current||next.revision>=current.current.revision)){const previous=current.current;if(previous?.state!==next.state&&root.current?.contains(document.activeElement)&&document.activeElement?.tagName==="BUTTON")returnFocus.current=true;current.current=next;setStatus(next);if(next.state==="completed"&&previous?.state!=="completed")complete.current();}};
 useLayoutEffect(()=>{if(returnFocus.current){returnFocus.current=false;(root.current?.querySelector<HTMLElement>("button:not(:disabled)")??root.current?.querySelector<HTMLElement>("[role=status]"))?.focus({preventScroll:true});}},[status?.state,busy]);
 useEffect(()=>{if(initial)receive(initial);},[initial]);
 useEffect(()=>{if(initial!==undefined)return;let mounted=true;void invoke<AutoNotesStatus|null>("library_request",{request:{op:"auto_notes_status",meeting_id:meetingId}}).then(next=>{if(mounted)receive(next);}).catch(()=>{});return()=>{mounted=false;};},[meetingId]);
 useEffect(()=>{
  if(!status||(!["awaiting","queued","running"].includes(status.state)&&poll===0))return;
  let alive=true,timer:ReturnType<typeof setTimeout>;const sequence=++epoch.current;
  const refresh=async()=>{try{const next=await invoke<AutoNotesStatus|null>("library_request",{request:{op:"auto_notes_status",meeting_id:meetingId}});if(alive&&sequence===epoch.current){receive(next);setError("");}}catch{if(alive&&sequence===epoch.current)setError(translate("자동 정리 상태를 확인하지 못했습니다. 서버 연결을 복구하면 다시 확인합니다."));}finally{if(alive&&sequence===epoch.current&&["awaiting","queued","running"].includes(current.current?.state??""))timer=setTimeout(refresh,2000);}};
  void refresh();return()=>{alive=false;++epoch.current;clearTimeout(timer);};
 },[meetingId,status?.state,poll]);
 const command=async(op:"cancel_auto_notes"|"retry_auto_notes")=>{if(busy)return;const sequence=++commandEpoch.current;++epoch.current;setBusy(true);setError("");try{const next=await invoke<AutoNotesStatus>("library_request",{request:{op,meeting_id:meetingId}});if(alive.current&&sequence===commandEpoch.current)receive(next);}catch(cause){if(alive.current&&sequence===commandEpoch.current)setError(String(cause));}finally{if(alive.current&&sequence===commandEpoch.current){setBusy(false);setPoll(value=>value+1);}}};
 if(!status||status.state==="off")return null;
 const stateLabel=t(labelKeys[status.state]);
 return <section ref={root} className="auto-notes" data-state={status.state} aria-label={t("자동 회의록 정리")}><p role="status" tabIndex={-1} title={stateLabel}>{status.state==="completed"?<Check size={20} aria-hidden="true"/>:status.state==="running"||status.state==="queued"?<LoaderCircle size={20} className="busy-icon" aria-hidden="true"/>:status.state==="awaiting"?<Clock size={20} aria-hidden="true"/>:status.state==="failed"||status.state==="skipped"?<TriangleAlert size={20} aria-hidden="true"/>:<X size={20} aria-hidden="true"/>}<span>{stateLabel}</span></p>{status.error&&<p>{status.error}</p>}<div>{status.state==="completed"&&onRead&&<button className="auto-notes-action" title={t("정리본으로 이동")} aria-label={t("정리본으로 이동")} onClick={onRead}><NotebookPen size={18} aria-hidden="true"/><span>{t("보기")}</span></button>}{["awaiting","queued","running"].includes(status.state)&&<button className="auto-notes-action" disabled={busy||disabled} title={t("자동 정리 취소")} aria-label={t("자동 정리 취소")} onClick={()=>void command("cancel_auto_notes")}>{busy?<LoaderCircle size={18} className="busy-icon" aria-hidden="true"/>:<Square size={16} aria-hidden="true"/>}<span>{t("취소")}</span></button>}{canRetry&&["failed","cancelled"].includes(status.state)&&<button className="auto-notes-action" disabled={busy||disabled} title={t("자동 정리 다시 시도")} aria-label={t("자동 정리 다시 시도")} onClick={()=>void command("retry_auto_notes")}>{busy?<LoaderCircle size={18} className="busy-icon" aria-hidden="true"/>:<RotateCcw size={18} aria-hidden="true"/>}<span>{t("다시 시도")}</span></button>}</div>{error&&<div><p role="alert">{error}</p><button onClick={()=>setPoll(value=>value+1)}>{t("상태 다시 확인")}</button></div>}</section>;
}
