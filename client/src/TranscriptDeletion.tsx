import React,{ReactNode,useEffect,useLayoutEffect,useRef,useState} from 'react';
import {Trash2,X,LoaderCircle} from 'lucide-react';
import {archiveRequest} from './ArchiveControls';
import {captionTime} from './speakers';
import {t as translate,useT} from './i18n';
import type {MeetingDetail} from './MeetingLibrary';
export interface CaptionSelection {ids:Set<string>;toggle:(id:string)=>void;disabled:boolean}
interface Review {meeting_id:string;version:string;review_token:string;caption_count:number;remaining_count:number;items:MeetingDetail['captions']}
export function TranscriptDeletion({meeting,visibleIds,disabled,onBusy,onDeleted,children}:{meeting:MeetingDetail;visibleIds?:string[];disabled:boolean;onBusy:(busy:boolean)=>void;onDeleted:(meeting:MeetingDetail)=>void;children:(selection:CaptionSelection|null)=>ReactNode}){
 const {t}=useT();
 const [selecting,setSelecting]=useState(false),[ids,setIds]=useState<string[]>([]),[review,setReview]=useState<Review|null>(null),[confirmed,setConfirmed]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const root=useRef<HTMLElement>(null),opener=useRef<HTMLButtonElement>(null),previewButton=useRef<HTMLButtonElement>(null),reviewHeading=useRef<HTMLHeadingElement>(null),alert=useRef<HTMLParagraphElement>(null),alive=useRef(true),epoch=useRef(0);
 const scope=meeting.id+':'+(meeting.transcript_storage?.revision??0)+':'+meeting.captions.map(c=>c.id).join(',');
 useEffect(()=>{++epoch.current;setSelecting(false);setIds([]);setReview(null);setConfirmed(false);setError('');},[scope]);
 useEffect(()=>{onBusy(busy);},[busy,onBusy]);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;++epoch.current;onBusy(false);};},[]);
 useLayoutEffect(()=>{if(review){reviewHeading.current?.focus({preventScroll:true});reviewHeading.current?.scrollIntoView?.({block:'nearest'});}},[review]);
 useLayoutEffect(()=>{if(error){alert.current?.focus({preventScroll:true});alert.current?.scrollIntoView?.({block:'nearest'});}},[error]);
 const close=()=>{if(busy)return;setSelecting(false);setIds([]);setReview(null);setConfirmed(false);setError('');opener.current?.focus();};
 const toggle=(id:string)=>{if(disabled||busy)return;setError('');if(!ids.includes(id)&&ids.length>=200){setError(t('한 번에 200개까지 선택해 주세요.'));return;}setIds(previous=>previous.includes(id)?previous.filter(i=>i!==id):[...previous,id]);};
 const eligible=(visibleIds??meeting.captions.map(c=>c.id)).slice(0,200);
 const allEligibleSelected=eligible.length>0&&eligible.every(id=>ids.includes(id));
 const toggleAll=()=>{if(disabled||busy)return;setError('');if(allEligibleSelected){setIds([]);}else{const source=visibleIds??meeting.captions.map(c=>c.id);if(source.length>200)setError(t('한 번에 최대 200개까지 선택되었습니다.'));setIds(source.slice(0,200));}};
 const preview=async()=>{
  if(disabled||busy||!ids.length)return;
  const task=++epoch.current;setBusy(true);setError('');
  try{
   const value=await archiveRequest<Review>('transcript_delete_preview',{meeting_id:meeting.id,caption_ids:ids});
   if(!alive.current||task!==epoch.current)return;
   if(value?.meeting_id!==meeting.id||typeof value.review_token!=='string'||!value.review_token||!Array.isArray(value.items)||value.items.length!==ids.length||value.caption_count!==ids.length||new Set(value.items.map(c=>c.id)).size!==ids.length||value.items.some(c=>!ids.includes(c.id)))throw new Error(translate('삭제 검토 결과가 선택한 전사와 다릅니다. 다시 확인해 주세요.'));
   setReview(value);setConfirmed(false);
  }catch(cause){if(alive.current&&task===epoch.current)setError(String(cause));}
  finally{if(alive.current)setBusy(false);}
 };
 const commit=async()=>{
  if(disabled||busy||!review||!confirmed)return;
  const task=++epoch.current;setBusy(true);setError('');
  try{
   const value=await archiveRequest<{deleted_count:number;meeting:MeetingDetail}>('transcript_delete_confirm',{review_token:review.review_token,confirmed:true});
   if(!alive.current||task!==epoch.current)return;
   if(value?.meeting?.id!==meeting.id||value.deleted_count!==review.caption_count||!Array.isArray(value.meeting.captions)||value.meeting.captions.some(c=>review.items.some(i=>i.id===c.id)))throw new Error(translate('삭제 결과를 확인하지 못했습니다. 보관함을 다시 열어 확인해 주세요.'));
   setReview(null);setSelecting(false);setIds([]);onDeleted(value.meeting);
   window.setTimeout(()=>{const target=opener.current??document.querySelector<HTMLButtonElement>('.library-transcript-heading button');target?.focus({preventScroll:true});target?.scrollIntoView?.({block:'nearest'});},0);
  }catch(cause){if(alive.current&&task===epoch.current)setError(translate('{error} 삭제 여부가 불확실하면 보관함을 다시 열어 확인해 주세요.',{error:String(cause)}));}
  finally{if(alive.current)setBusy(false);}
 };
 return <section className="transcript-deletion" ref={root} aria-label={t("원문 전사 관리")} onKeyDown={event=>{if(event.key==='Escape'&&selecting){event.preventDefault();event.stopPropagation();if(busy)return;if(review){setReview(null);setConfirmed(false);setError('');window.setTimeout(()=>previewButton.current?.focus(),0);}else close();}}}>
  <div className="transcript-selection-toolbar" hidden={!meeting.captions.length}>
   <button ref={opener} title={t("전사 일부 삭제")} aria-label={t("전사 일부 삭제")} aria-expanded={selecting} disabled={disabled||busy} onClick={()=>{if(selecting)close();else{setSelecting(true);setError('');}}}><Trash2 size={18} aria-hidden="true"/><span>{t("전사 일부 삭제")}</span></button>
   {selecting&&!review&&<><span role="status" aria-label={t("{count}개 선택",{count:ids.length})}>{ids.length}</span>{eligible.length>0&&<button type="button" disabled={disabled||busy} onClick={toggleAll}>{allEligibleSelected?t('선택 해제'):t('전체 선택')}</button>}<button ref={previewButton} disabled={disabled||busy||!ids.length} onClick={()=>void preview()}>{busy?<LoaderCircle size={20} className="busy-icon" aria-hidden="true"/>:t('삭제 검토')}</button><button title={t("선택 취소")} aria-label={t("선택 취소")} disabled={busy} onClick={close}><X size={20} aria-hidden="true"/></button></>}
  </div>
  {error&&<p className="form-error" role="alert" ref={alert} tabIndex={-1}>{error}</p>}
  <div hidden={Boolean(review)}>{children(selecting?{ids:new Set(ids),toggle,disabled:disabled||busy}:null)}</div>
  {review&&<section className="transcript-deletion-review" aria-label={t("선택 전사 삭제 검토")}>
   <h3 ref={reviewHeading} tabIndex={-1}>{t("{count}개 발화 삭제",{count:review.caption_count})}</h3>
   <ol>{review.items.map(c=><li key={c.id}><time>{captionTime(c.start_sample)}</time><p lang={c.language}>{c.text}</p>{c.translation&&<p className="library-translation" lang={c.target_language}>{c.translation}</p>}</li>)}</ol>
   <p>{t("선택한 원문·번역과 연결된 화자 수정·중요 표시를 삭제합니다. 이 회의 관련 질문 이력 전체와 준비 요약도 제거됩니다. 나머지 발화 {count}개는 유지됩니다.",{count:review.remaining_count})}</p>
   <p>{t("정리본·버전 이력·직접 쓴 메모·이미지·기존 백업에는 내용이 남을 수 있습니다. 필요한 정리본은 삭제 후 직접 수정하거나 다시 정리해 주세요.")}</p>
   <label className="check-label"><input type="checkbox" checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>{t("되돌릴 수 없음을 확인했습니다.")}</label>
   <div className="transcript-deletion-actions"><button disabled={busy} onClick={()=>{setReview(null);setConfirmed(false);setError('');window.setTimeout(()=>previewButton.current?.focus(),0);}}>{t("선택으로 돌아가기")}</button><button className="library-danger" disabled={disabled||busy||!confirmed} onClick={()=>void commit()}>{busy?t('삭제 중…'):t('선택 전사 삭제')}</button></div>
  </section>}
 </section>;
}
