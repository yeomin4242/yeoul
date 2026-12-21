import {useEffect,useRef,useState} from 'react';
import {archiveRequest} from './ArchiveControls';
export interface ArchiveReadState {source_version:string;retired_session_ids:string[];retired_caption_keys?:string[]}
/** Refresh after sleep/reconnect; keep maintenance away from records being read. */
export function useArchiveLease(enabled:boolean,sessions:string[],onRead:(state:ArchiveReadState,changed:boolean)=>void,captionKeys:string[]=[]){
 const callback=useRef(onRead);callback.current=onRead;
 const version=useRef<string|undefined>(undefined),[error,setError]=useState(''),[retry,setRetry]=useState(0);
 // New captions do not change the server's global reader hold. Keep its
 // cadence stable and snapshot the latest keys only when a read is due.
 const captions=useRef(captionKeys);captions.current=captionKeys;
 const scope=JSON.stringify([...new Set(sessions)].sort());
 useEffect(()=>{
  if(!enabled){setError('');return;}
  let alive=true,pending=false;
  const touch=async(initial=false)=>{
   if(pending||!initial&&(document.visibilityState==='hidden'||!document.hasFocus()))return;
   pending=true;
   try{
    const ids=JSON.parse(scope) as string[],retired:string[]=[],missing:string[]=[];const keys=[...new Set(captions.current)].sort();let current:string|undefined;
    for(let offset=0;offset<Math.max(1,ids.length,keys.length);offset+=1000){
     const value=await archiveRequest<ArchiveReadState>('retention_touch',{session_ids:ids.slice(offset,offset+1000),...(keys.length?{caption_keys:keys.slice(offset,offset+1000)}:{})});
     if(!alive)return;
     if(!value||typeof value.source_version!=='string'||!value.source_version||!Array.isArray(value.retired_session_ids)||value.retired_session_ids.some(id=>!ids.slice(offset,offset+1000).includes(id))||current&&current!==value.source_version||value.retired_caption_keys!==undefined&&(!Array.isArray(value.retired_caption_keys)||value.retired_caption_keys.some(k=>!keys.slice(offset,offset+1000).includes(k))))throw new Error('보관함 상태를 다시 확인해 주세요.');
     current=value.source_version;retired.push(...value.retired_session_ids);missing.push(...(value.retired_caption_keys??[]));
    }
    if(alive&&current){const changed=version.current!==undefined&&version.current!==current;version.current=current;setError('');callback.current({source_version:current,retired_session_ids:retired,...(keys.length?{retired_caption_keys:missing}:{})},changed);}
   }catch{if(alive)setError('보관함의 최신 상태를 확인하지 못했습니다. 연결을 복구한 뒤 다시 확인해 주세요.');}
   finally{pending=false;}
  };
  void touch(true);const timer=window.setInterval(()=>void touch(),20000);
  const focus=()=>void touch();window.addEventListener('focus',focus);document.addEventListener('visibilitychange',focus);
  return()=>{alive=false;window.clearInterval(timer);window.removeEventListener('focus',focus);document.removeEventListener('visibilitychange',focus);};
 },[enabled,scope,retry]);
 return {error,retry:()=>setRetry(value=>value+1)};
}
