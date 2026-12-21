import {useEffect,useRef,useState} from "react";
import {invoke} from "./api";
import {speakerLabel} from "./speakers";
export interface AnnotationState { revision:number; aliases:Record<string,string>; merges:Record<string,number>; overrides:Record<string,number|null>; bookmarks:string[]; raw_notes:string; can_undo:boolean; last_change:string }
export const emptyAnnotations = ():AnnotationState=>({revision:0,aliases:{},merges:{},overrides:{},bookmarks:[],raw_notes:"",can_undo:false,last_change:""});
export interface AnnotationScope {meetingId?:string;sessionId?:string;key:string;persistent:boolean}
export type AnnotationOperation = {type:"rename_speaker";speaker_id:number;name:string}|{type:"merge_speaker";from_id:number;into_id:number}|{type:"assign_caption";caption_key:string;speaker_id?:number|null;automatic?:boolean}|{type:"bookmark";caption_key:string;enabled:boolean}|{type:"save_raw_notes";text:string}|{type:"undo"};
export function speakerRoot(id:number|null|undefined,state:AnnotationState){const seen=new Set<number>();while(id!=null&&state.merges[String(id)]!=null&&!seen.has(id)){seen.add(id);id=state.merges[String(id)];}return id;}
export function annotatedSpeaker(key:string,id:number|null|undefined,status:string|undefined,state:AnnotationState,parentKey?:string){
 if(!Object.prototype.hasOwnProperty.call(state.overrides,key)&&parentKey&&Object.prototype.hasOwnProperty.call(state.overrides,parentKey))key=parentKey;
 const manual=Object.prototype.hasOwnProperty.call(state.overrides,key), value=speakerRoot(manual?state.overrides[key]:id,state);
 return {id:value,label:state.aliases[String(value)]?`${state.aliases[String(value)]} · 화자 ${value}`:speakerLabel(value,manual?"uncertain":status),corrected:manual||value!==id};
}
export function useAnnotationActions(scope:AnnotationScope|undefined,state:AnnotationState,onChange:(next:AnnotationState)=>void){
 const [saving,setSaving]=useState(false),[error,setError]=useState("");const current=useRef(state),pending=useRef<string|null>(null),epoch=useRef("");
 current.current=state;epoch.current=scope?.key??"";
 useEffect(()=>{setSaving(pending.current===(scope?.key??""));setError("");},[scope?.key]);
 const update=async(operation:AnnotationOperation)=>{
  if(!scope)throw new Error("회의를 먼저 시작해 주세요.");
  if(pending.current===scope.key)throw new Error("앞선 변경을 저장하고 있습니다. 잠시 뒤 다시 시도해 주세요.");
  const key=scope.key;pending.current=key;setSaving(true);setError("");
  try {const result=await invoke<AnnotationState>("library_request",{request:{op:"update_annotations",...(scope.meetingId?{meeting_id:scope.meetingId}:{session_id:scope.sessionId}),expected_revision:current.current.revision,operation}});
   if(epoch.current===key){current.current=result;onChange(result);}return result;
  } catch(cause){const message=String(cause);if(epoch.current===key){setError(message);
    // Refresh only metadata after a conflict or lost acknowledgement; the memo
    // editor keeps its dirty local draft until the user saves it again.
    if(scope.meetingId)try{const detail=await invoke<{annotations?:AnnotationState}>("library_request",{request:{op:"get",meeting_id:scope.meetingId}});if(epoch.current===key&&detail.annotations){current.current=detail.annotations;onChange(detail.annotations);}}catch{}
   }throw new Error(message);}
  finally{if(pending.current===key)pending.current=null;if(epoch.current===key)setSaving(false);}
 };
 return {update,saving,error};
}
