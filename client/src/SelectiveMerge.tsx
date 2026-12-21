import React,{useEffect,useRef,useState} from 'react';
import {invoke} from '@tauri-apps/api/core';
import {Copy,LoaderCircle,Search,Square,X} from 'lucide-react';
import {Select} from './ui/Select';
import {HelpDisclosure} from './ui/HelpDisclosure';
import {dateLocale,t as translate,useT} from './i18n';

type Action='import'|'copy'|'replace';
interface Item {id:string;title:string;started_at:number;folder:string;trashed_at:number|null;current:{title:string;started_at:number;trashed_at:number|null}|null}
interface Catalog {items:Item[];total:number;next_offset:number|null;folders:string[];folders_truncated?:boolean}
interface Summary {meetings:number;new:number;copies:number;replacements:number;captions:number;screens:number;versions:number;questions:number;excluded_questions:number;preparation_snapshots:number;affected_current_questions:number;affected_current_preparations:number}
interface Review {review_token:string;selection:{id:string;action:Action}[];summary:Summary}
const selectedEntries=(selection:Record<string,Action>)=>Object.entries(selection).sort(([a],[b])=>a<b?-1:a>b?1:0).map(([id,action])=>({id,action}));
export function SelectiveMerge({token,disabled,onBusy,onCommit}:{token:string;disabled:boolean;onBusy:(value:boolean)=>void;onCommit:(review:string,target:HTMLElement)=>void}){
 const {t,locale}=useT();
 const [catalog,setCatalog]=useState<Catalog|null>(null),[selection,setSelection]=useState<Record<string,Action>>({}),[review,setReview]=useState<Review|null>(null),[confirmed,setConfirmed]=useState(false),[working,setWorking]=useState(false),[error,setError]=useState('');
 const [query,setQuery]=useState(''),[folder,setFolder]=useState<string|null>(null),[trash,setTrash]=useState('all');
 const known=useRef<Record<string,Item>>({});
 const alive=useRef(true),epoch=useRef(0),running=useRef<string|null>(null),reviewPanel=useRef<HTMLElement>(null),busy=useRef(onBusy);busy.current=onBusy;
 const selectedRef=useRef(selection);selectedRef.current=selection;
 const [applied,setApplied]=useState<Record<string,unknown>>({query:'',trash:'all'});
 const filters=()=>({query,...(folder!==null?{folder}:{}),trash});
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;epoch.current++;if(running.current)void invoke('cancel_notes',{requestId:running.current}).catch(()=>{});busy.current(false);};},[]);
 useEffect(()=>{busy.current(working);},[working]);
 const request=async<T,>(action:string,args:Record<string,unknown>,accept:(value:T)=>void)=>{
  if(running.current||disabled)return;const sequence=++epoch.current,id='merge-'+crypto.randomUUID();running.current=id;setWorking(true);setError('');
  try{const value=await invoke<T&{cancelled?:boolean}>('archive_backup',{action,requestId:id,restoreToken:token,...args});if(alive.current&&sequence===epoch.current&&!value?.cancelled)accept(value);}
  catch(cause){if(alive.current&&sequence===epoch.current)setError(String(cause));}
  finally{if(running.current===id){running.current=null;if(alive.current&&sequence===epoch.current)setWorking(false);}}
 };
 const acceptCatalog=(value:Catalog,append=false,sourceFilters?:Record<string,unknown>)=>{
  if(!value||!Array.isArray(value.items)||!Array.isArray(value.folders)||!Number.isInteger(value.total)||value.items.some(item=>typeof item.id!=='string'||typeof item.title!=='string'||typeof item.folder!=='string'||typeof item.started_at!=='number')||value.next_offset!==null&&(!Number.isInteger(value.next_offset)||value.next_offset<0))throw new Error(translate('백업 회의 목록 형식을 확인하지 못했습니다. 서버를 업데이트한 뒤 다시 검토해 주세요.'));
  for(const item of value.items)known.current[item.id]=item;
  if(sourceFilters)setApplied(sourceFilters);
  setCatalog(previous=>append&&previous?{...value,items:[...previous.items,...value.items.filter(item=>!previous.items.some(old=>old.id===item.id))]}:value);
 };
 const load=(override:Record<string,unknown>={})=>{const next={...filters(),...override};return request<Catalog>('merge_list',{filters:next,offset:0},value=>acceptCatalog(value,false,next));};
 useEffect(()=>{void load();},[token]);
 useEffect(()=>{if(review){reviewPanel.current?.scrollIntoView?.({block:'center'});reviewPanel.current?.focus({preventScroll:true});}},[review]);
 const choose=(id:string,action:Action|'skip')=>{
  if(running.current){void invoke('cancel_notes',{requestId:running.current}).catch(()=>{});running.current=null;epoch.current++;setWorking(false);}
  setReview(null);setConfirmed(false);const next={...selectedRef.current};
  if(action==='skip')delete next[id];else if(next[id]||Object.keys(next).length<1000)next[id]=action;else{setError(t('한 번에 1,000개까지 가져올 수 있습니다. 나눠서 선택해 주세요.'));return;}
  selectedRef.current=next;setSelection(next);
 };
 const selectVisible=()=>void request<Catalog>('merge_list',{filters:applied,offset:0,pageSize:1000},value=>{
  if(!value||!Array.isArray(value.items)||!Number.isInteger(value.total)||value.total>1000||value.next_offset!==null)throw new Error(translate('한 번에 1,000개까지 가져올 수 있습니다. 검색·폴더 범위를 좁혀 선택해 주세요.'));
  for(const item of value.items)known.current[item.id]=item;
  setReview(null);setConfirmed(false);const next={...selectedRef.current};for(const item of value.items)if(!item.current&&!next[item.id])next[item.id]='import';if(Object.keys(next).length>1000)throw new Error(translate('기존 선택을 포함해 1,000개까지 선택할 수 있습니다.'));selectedRef.current=next;setSelection(next);
 });
 const check=()=>{
  const requested=selectedEntries(selection);void request<Review>('merge_preview',{selection:requested},value=>{
   if(JSON.stringify(selectedEntries(selectedRef.current))!==JSON.stringify(requested))return;
   if(!value?.review_token||JSON.stringify(value.selection)!==JSON.stringify(requested)||!value.summary||['meetings','new','copies','replacements','captions','screens','versions','questions','excluded_questions','preparation_snapshots','affected_current_questions','affected_current_preparations'].some(key=>{const n=value.summary[key as keyof Summary];return !Number.isInteger(n)||n<0;})||value.summary.meetings!==requested.length||value.summary.new!==requested.filter(item=>item.action==='import').length||value.summary.copies!==requested.filter(item=>item.action==='copy').length||value.summary.replacements!==requested.filter(item=>item.action==='replace').length)throw new Error(translate('선택한 회의의 병합 범위를 확인하지 못했습니다. 다시 검토해 주세요.'));
   setConfirmed(false);setReview(value);
  });
 };
 const draft=filters(),filtersChanged=draft.query!==applied.query||(draft.folder??null)!==(applied.folder??null)||draft.trash!==applied.trash;
 const blocked=disabled||working,count=Object.keys(selection).length;
 return <section className="selective-merge" aria-label={t("선택한 회의 가져오기")}>
  <form className="merge-filters" onSubmit={event=>{event.preventDefault();void load();}}><label className="merge-search"><span className="sr-only">{t("백업 회의 검색")}</span><input type="search" placeholder={t("백업 회의 검색")} aria-label={t("백업 회의 검색")} maxLength={200} disabled={blocked} value={query} onChange={event=>setQuery(event.target.value)}/></label><button title={t("백업 검색 적용")} aria-label={t("백업 검색 적용")} disabled={blocked}><Search size={20} aria-hidden="true"/></button><label><span className="sr-only">{t("백업 폴더")}</span><Select aria-label={t("백업 폴더")} disabled={blocked} value={folder===null?"all":"folder:"+folder} onChange={event=>{const value=event.target.value==="all"?null:event.target.value.slice(7);setFolder(value);void load({folder:value??undefined});}}><option value="all">{t("모든 폴더")}</option>{catalog?.folders.includes("")&&<option value="folder:">{t("미분류")}</option>}{catalog?.folders.filter(Boolean).map(value=><option key={value} value={"folder:"+value}>{value}</option>)}</Select></label><label><span className="sr-only">{t("휴지통 포함 범위")}</span><Select aria-label={t("백업 휴지통 범위")} disabled={blocked} value={trash} onChange={event=>{setTrash(event.target.value);void load({trash:event.target.value});}}><option value="all">{t("휴지통 포함")}</option><option value="exclude">{t("휴지통 제외")}</option><option value="only">{t("휴지통만")}</option></Select></label></form>
  {catalog&&<><div className="merge-selection-toolbar"><button title={filtersChanged?t("검색을 적용한 뒤 선택하세요"):undefined} disabled={blocked||filtersChanged} onClick={selectVisible}>{t("이 범위의 새 회의 선택")}</button>{count>0&&<button disabled={blocked} onClick={()=>{setSelection({});setReview(null);setConfirmed(false);}}>{t("선택 해제")}</button>}<span role="status" aria-atomic="true" aria-label={t("{count}개 선택 · 검색 결과 {total}개",{count,total:catalog.total})}>{t("{count}개 선택",{count})}</span></div><ul className="merge-meetings">{catalog.items.map(item=><li key={item.id}><label><input type="checkbox" aria-label={t("{title} 가져오기",{title:item.title})} checked={Boolean(selection[item.id])} disabled={blocked} onChange={event=>choose(item.id,event.target.checked?(item.current?'copy':'import'):'skip')}/><span><strong>{item.title}</strong><small>{new Date(item.started_at*1000).toLocaleDateString(dateLocale(locale))}{item.folder?` · ${item.folder}`:''}{item.trashed_at!==null?t(' · 휴지통'):''}</small></span></label>{item.current&&<div className="merge-duplicate"><Copy size={16} role="img" aria-label={t("현재 보관함과 같은 회의 ID")}/><Select aria-label={t("{title} 중복 처리",{title:item.title})} disabled={blocked} value={selection[item.id]??'skip'} onChange={event=>choose(item.id,event.target.value as Action|'skip')}><option value="skip">{t("건너뛰기")}</option><option value="copy">{t("사본 추가")}</option><option value="replace">{t("교체")}</option></Select></div>}</li>)}</ul>{catalog.next_offset!==null&&<button disabled={blocked||filtersChanged} onClick={()=>void request<Catalog>('merge_list',{filters:applied,offset:catalog.next_offset},value=>acceptCatalog(value,true))}>{t("더 보기")}</button>}{catalog.total===0&&<p>{t("조건에 맞는 회의가 없습니다.")}</p>}</>}
  {count>0&&<details className="merge-selected"><summary>{t("선택한 회의 {count}개",{count})}</summary><ul>{selectedEntries(selection).map(item=><li key={item.id}><span>{known.current[item.id]?.title??item.id}{item.action==='copy'?t(' · 사본'):item.action==='replace'?t(' · 교체'):''}</span><button title={t("선택에서 제외")} aria-label={t("{title} 선택에서 제외",{title:known.current[item.id]?.title??item.id})} disabled={blocked} onClick={()=>choose(item.id,'skip')}><X size={20} aria-hidden="true"/></button></li>)}</ul></details>}
  {catalog?.folders_truncated&&<p role="status">{t("폴더가 많아 일부만 표시합니다. 회의 제목 검색을 함께 사용해 주세요.")}</p>}
  {working&&<div className="merge-progress" role="status"><LoaderCircle size={18} className="busy-icon" aria-hidden="true"/><span>{t("백업 목록·선택 범위 확인 중")}</span><button title={t("선택 확인 취소")} aria-label={t("선택 확인 취소")} onClick={()=>{if(running.current)void invoke('cancel_notes',{requestId:running.current}).catch(cause=>setError(String(cause)));}}><Square size={20} aria-hidden="true"/></button></div>}
  {!review&&<button className="library-primary" disabled={blocked||!count} onClick={check}>{t("선택 확인")}</button>}
  {review&&<section className="merge-confirm" aria-label={t("선택 병합 영향 확인")} ref={reviewPanel} tabIndex={-1}><h3>{t("회의 {count}개 가져오기",{count:review.summary.meetings})}</h3><p>{t("자막 {captions}개 · 화면 {screens}장 · 정리본 이력 {versions}개",{captions:review.summary.captions,screens:review.summary.screens,versions:review.summary.versions})}</p>{review.summary.copies>0&&<p>{t("사본 {count}개 추가",{count:review.summary.copies})}</p>}{review.summary.replacements>0&&<p className="notice">{t("현재 회의 {replacements}개를 백업 내용으로 교체합니다. 기존 질문 {questions}개는 제거하고, 관련 준비 {preparations}개의 연결·브리핑을 다시 확인해야 합니다.",{replacements:review.summary.replacements,questions:review.summary.affected_current_questions,preparations:review.summary.affected_current_preparations})}</p>}{review.summary.excluded_questions>0&&<p className="notice">{t("선택하지 않은 회의를 함께 참고한 질문 이력 {count}개는 가져오지 않습니다.",{count:review.summary.excluded_questions})}</p>}<label className="check-label"><input type="checkbox" aria-label={t("선택 병합 내용 확인")} checked={confirmed} disabled={blocked} onChange={event=>setConfirmed(event.target.checked)}/>{review.summary.replacements?t('선택한 기록의 교체와 관련 기록 변경을 확인했습니다.'):t('선택한 회의를 가져오겠습니다.')}</label><button className="library-primary" disabled={blocked||!confirmed} onClick={event=>onCommit(review.review_token,event.currentTarget)}>{t("가져오기")}</button></section>}
  <HelpDisclosure label={t("선택 가져오기 안내")}><p>{t("회의의 원문·번역·원본 화면·메모·화자 수정·정리본 이력·당시 문맥과 준비 사본을 가져옵니다. 현재 템플릿·용어·저장 질문·준비 목록은 유지합니다. 모든 참고 회의를 선택한 질문 이력만 함께 가져옵니다. 중복은 기본적으로 건너뜁니다. 실행 직전 보관함 전체의 복구 사본을 남기며, 자동 정리는 멈춘 상태로 가져옵니다. 선택은 최대 1,000개이며 검토는 10분 동안 유효합니다.")}</p></HelpDisclosure>
  {error&&<div><p role="alert">{error}</p><button disabled={blocked} onClick={()=>void load()}>{t("목록 다시 확인")}</button></div>}
 </section>;
}
