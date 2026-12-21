import React,{useRef,useEffect,useState} from 'react';
import {ListChecks} from 'lucide-react';
import {invoke} from './api';
import {partKey} from './captionParts';
import {captionTime} from './speakers';
import {useT} from './i18n';
import type {MeetingDetail} from './MeetingLibrary';
export interface ReviewItem {id:string;kind:'translation'|'bookmark'|'gap';caption_id?:string;session_id:string;session_ordinal?:number;source:string;start_sample:number;end_sample:number;source_hash?:string;text?:string;retry_eligible:boolean;retry_translation?:string|null;bookmarked?:boolean}
export function MeetingReview({meeting,disabled,onJump,onUpdated}:{meeting:MeetingDetail;disabled:boolean;onJump:(item:ReviewItem)=>void;onUpdated:(value:MeetingDetail)=>void}){
 const {t}=useT();
 const [busy,setBusy]=useState(''),[error,setError]=useState('');const alive=useRef(true);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
 const retry=async(item:ReviewItem)=>{if(disabled||busy)return;setBusy(item.id);setError('');try{const next=await invoke<MeetingDetail>('library_request',{request:{op:'review_retry',meeting_id:meeting.id,caption_id:item.caption_id,source_hash:item.source_hash}});if(alive.current)onUpdated(next);}catch(cause){if(alive.current)setError(String(cause));}finally{if(alive.current)setBusy('');}};
 const marks=new Set(meeting.annotations?.bookmarks??[]);
 const marked=(caption:MeetingDetail['captions'][number])=>marks.has(caption.key??caption.id)||(caption.parts??[]).some(p=>marks.has(partKey(caption.key??caption.id,p.index)));
 const existing=(meeting.review_items??[]).filter(item=>item.kind!=='bookmark'||meeting.captions.some(c=>c.id===item.caption_id&&marked(c))).map(item=>({...item,bookmarked:meeting.captions.some(c=>c.id===item.caption_id&&marked(c))}));
 const items:ReviewItem[]=[...existing,...meeting.captions.filter(c=>marked(c)&&!existing.some(item=>item.caption_id===c.id)).map(c=>({id:c.id,kind:'bookmark' as const,caption_id:c.id,session_id:c.session_id??'',session_ordinal:c.session_ordinal,source:c.source,start_sample:c.start_sample,end_sample:c.end_sample,text:c.text,retry_eligible:false,bookmarked:true}))];
 return <details className="meeting-review"><summary aria-label={t("검토할 항목 ({count})",{count:meeting.page_state?.totals.review??items.length})}><ListChecks size={20} aria-hidden="true"/><span>{t("검토할 항목")}</span>{items.length>0&&<span className="disclosure-count" aria-hidden="true">{meeting.page_state?.totals.review??items.length}</span>}</summary>{!items.length?<p>{t("검토할 번역 실패·누락·중요 표시가 없습니다.")}</p>:<ul>{items.map(item=><li key={item.id} data-kind={item.kind}><button disabled={disabled||!!busy} onClick={()=>onJump(item)}>{item.kind==='gap'?t('오디오 누락'):item.kind==='translation'?t('번역 확인'):t('중요 표시')} · {t("연결 {number}",{number:(item.session_ordinal??0)+1})} · {item.source==='mic'?t('마이크'):t('시스템')} · {captionTime(item.start_sample)}{item.bookmarked?t(' · 중요'):''}</button>{item.text&&<p>{item.text}</p>}{item.retry_eligible&&<button disabled={disabled||!!busy} onClick={()=>void retry(item)}>{busy===item.id?t('번역 중…'):t('번역 다시 시도')}</button>}{item.retry_translation&&<div><strong>{t("검토용 재번역")}</strong><p>{item.retry_translation}</p></div>}</li>)}</ul>}{error&&<p role="alert">{error}</p>}<p className="library-help">{t("재번역은 검토용으로 별도 보관됩니다. 확정 자막은 유지됩니다.")}</p></details>;
}
