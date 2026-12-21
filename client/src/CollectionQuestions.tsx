import {ChevronDown,FolderSearch,RefreshCw,LoaderCircle} from "lucide-react";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {Select} from "./ui/Select";
import React,{useEffect,useRef,useState} from 'react';
import {archiveRequest,LibraryFilters} from './ArchiveControls';
import {MeetingQuestions,QuestionSource} from './MeetingQuestions';
import {dateLocale,t as translate,type UiLocale,useT} from './i18n';
export interface CollectionMember {id:string;title:string;recorded_at:number;notices:string[]}
export interface CollectionScope {selector:Record<string,unknown>;fingerprint:string;meeting_count:number;source_characters:number;evidence_count:number;excluded_count:number;first_recorded_at:number|null;last_recorded_at:number|null;members:CollectionMember[];next_offset:number|null}
export function collectionSelector(filters:LibraryFilters){const result:Record<string,unknown>={};for(const key of ['folder','tag','favorite','status','date_from','date_to'] as const)if(filters[key]!==undefined&&!(key==='favorite'&&!filters[key])&&!(key==='status'&&!filters[key])&&!(key==='tag'&&!filters[key]))result[key]=filters[key];return result;}
export const scopeDate=(value:number|null,locale?:UiLocale)=>value===null?translate('없음',undefined,locale):new Date(value*1000).toLocaleDateString(dateLocale(locale));
export function CollectionQuestions({filters,search,disabled,onBusy,onReference,sourceEpoch=0}:{sourceEpoch?:number;filters:LibraryFilters;search:string;disabled:boolean;onBusy:(value:boolean)=>void;onReference:(source:QuestionSource)=>void}){
 const {t,locale}=useT();
 const [open,setOpen]=useState(false),[mode,setMode]=useState<'filtered'|'all'|'past'>('filtered'),[snapshot,setSnapshot]=useState<CollectionScope|null>(null),[busy,setBusy]=useState(false),[working,setWorking]=useState(false),[error,setError]=useState('');
 const [past,setPast]=useState<{selector:Record<string,unknown>;last_question_at:number;question_count:number}[]>([]),[pastCursor,setPastCursor]=useState<string|null>(null),[pastSelector,setPastSelector]=useState<Record<string,unknown>>({}),[pastBusy,setPastBusy]=useState(false);
 const selector=mode==='all'?{}:mode==='past'?pastSelector:collectionSelector(filters),key=JSON.stringify(selector),epoch=useRef(0),selection=useRef(key);selection.current=key;
 // Server selector key order may differ; compare semantic keys, not object insertion order.
 const [reviewEpoch,setReviewEpoch]=useState(sourceEpoch);
 const matches=reviewEpoch===sourceEpoch&&snapshot&&JSON.stringify(Object.entries(snapshot.selector).sort())===JSON.stringify(Object.entries(selector).sort());
 useEffect(()=>()=>{epoch.current++;},[]);
 useEffect(()=>{if(!open||working)return;let disposed=false;void archiveRequest<{items:typeof past;next_cursor:string|null}>('collection_scopes').then(result=>{if(!disposed){setPast(Array.isArray(result?.items)?result.items:[]);setPastCursor(result?.next_cursor??null);}}).catch(e=>{if(!disposed)setError(String(e));});return()=>{disposed=true;};},[open,working,sourceEpoch]);
 async function moreScopes(){if(!pastCursor)return;setPastBusy(true);try{const result=await archiveRequest<{items:typeof past;next_cursor:string|null}>('collection_scopes',{cursor:pastCursor});setPast(old=>[...old,...result.items.filter(item=>!old.some(v=>JSON.stringify(v.selector)===JSON.stringify(item.selector)))]);setPastCursor(result.next_cursor);}catch(e){setError(String(e));}finally{setPastBusy(false);}}
 const scopeLabel=(value:Record<string,unknown>)=>[value.folder===undefined?t('모든 폴더'):value.folder===''?t('미분류'):t('폴더 {folder}',{folder:String(value.folder)}),value.tag?t('태그 {tag}',{tag:String(value.tag)}):'',value.favorite?t('즐겨찾기'):'',value.status?String(value.status):'',value.date_from!==undefined||value.date_to!==undefined?`${scopeDate(typeof value.date_from==='number'?value.date_from:null,locale)} ~ ${scopeDate(typeof value.date_to==='number'?value.date_to:null,locale)}`:''].filter(Boolean).join(' · ');

 async function preview(more=false){const task=++epoch.current,selected=key;setBusy(true);setError('');try{const next=await archiveRequest<CollectionScope>('collection_scope',{selector,...(more&&snapshot?{fingerprint:snapshot.fingerprint,offset:snapshot.next_offset}:{})});if(task===epoch.current&&selection.current===selected)setReviewEpoch(sourceEpoch);if(task===epoch.current&&selection.current===selected)setSnapshot(old=>more&&old?{...next,members:[...old.members,...next.members]}:next);}catch(e){if(task===epoch.current)setError(String(e));}finally{if(task===epoch.current)setBusy(false);}}
 return <section className={`collection-questions-wide ${open?"is-open":""}`} aria-label={t("폴더와 전체 회의 질문")}><button className="collection-open" title={t("폴더·전체 회의에 질문")} aria-label={open?t("폴더·전체 회의에 질문 접기"):t("폴더·전체 회의에 질문 열기")} aria-expanded={open} disabled={working} onClick={()=>setOpen(!open)}><FolderSearch size={20} aria-hidden="true"/><span>{t("모아 묻기")}</span><ChevronDown size={16} aria-hidden="true"/></button>{open&&<div>
  
  <div className="collection-scope-controls"><label><span className="sr-only">{t("전체 질문 범위")}</span><Select aria-label={t("전체 질문 범위")} value={mode} disabled={working||busy} onChange={e=>{setMode(e.target.value as 'filtered'|'all'|'past');setError('');}}><option value="filtered">{t("현재 필터")}</option><option value="all">{t("전체 회의")}</option>{mode==='past'&&<option value="past">{t("이전 범위")}</option>}</Select></label>
  <button className="collection-review" title={t("질문 범위 확인·새로고침")} aria-label={t("질문 범위 확인·새로고침")} disabled={disabled||working||busy||Boolean(filters.trash&&mode==='filtered')} onClick={()=>void preview()}>{busy?<LoaderCircle size={18} className="busy-icon" aria-hidden="true"/>:<RefreshCw size={18} aria-hidden="true"/>}<span>{t("범위 확인")}</span></button></div>
  {mode!=='all'&&Object.keys(selector).length>0&&<p className="collection-selected-scope">{scopeLabel(selector)}</p>}

  {past.length>0&&<details><summary>{t("이전 전체 질문 범위 ({count}{more}개)",{count:past.length,more:pastCursor?'+':''})}</summary><label>{t("이전 질문 범위")}<Select aria-label={t("이전 전체 질문 범위")} disabled={working||busy||pastBusy} value={mode==='past'?JSON.stringify(pastSelector):''} onChange={e=>{if(e.target.value){setPastSelector(JSON.parse(e.target.value));setMode('past');setError('');}}}><option value="">{t("이전 범위 선택")}</option>{past.map(item=><option key={JSON.stringify(item.selector)} value={JSON.stringify(item.selector)}>{scopeLabel(item.selector)} · {t("질문 {count}개",{count:item.question_count})} · {scopeDate(item.last_question_at,locale)}</option>)}</Select></label>{pastCursor&&<button disabled={working||busy||pastBusy} onClick={()=>void moreScopes()}>{t("이전 질문 범위 더 보기")}</button>}</details>}
  {search.trim()&&<p className="library-notice">{t("텍스트 검색은 질문 범위에 포함되지 않습니다.")}</p>}

  {filters.trash&&mode==='filtered'&&<p className="library-help">{t("휴지통을 나와 질문 범위를 선택하세요.")}</p>}
  {snapshot&&<div className="collection-scope-preview"><p role="status" className="sr-only">{t("원문·화면 글자·메모 {chars}자",{chars:snapshot.source_characters.toLocaleString()})}</p>

   {!matches&&<p role="status">{t("조건이 변경되었습니다. 질문 범위를 다시 확인하세요.")}</p>}
   <details><summary title={t("대상 회의 확인")} aria-label={t("대상 회의 확인 ({count}개)",{count:snapshot.meeting_count})}><FolderSearch size={20} aria-hidden="true"/><span>{t("{count}개 회의",{count:snapshot.meeting_count.toLocaleString()})}</span></summary><p className="library-meta">{scopeDate(snapshot.first_recorded_at,locale)}–{scopeDate(snapshot.last_recorded_at,locale)} · {t("{chars}자",{chars:snapshot.source_characters.toLocaleString()})}</p>{snapshot.excluded_count>0&&<p className="library-meta">{t("휴지통·기록 중 {count}개 제외",{count:snapshot.excluded_count})}</p>}<ol>{snapshot.members.map(member=><li key={member.id}>{scopeDate(member.recorded_at,locale)} · {member.title}</li>)}</ol>{snapshot.next_offset!==null&&<button disabled={busy||working||!matches} onClick={()=>void preview(true)}>{t("대상 회의 더 보기")}</button>}</details>
   <MeetingQuestions sourceEpoch={sourceEpoch} meetings={[]} collection={snapshot} disabled={disabled||working||!matches||snapshot.meeting_count===0||snapshot.evidence_count===0} onBusy={value=>{setWorking(value);onBusy(value);}} onReference={onReference}/>
  </div>}
  <HelpDisclosure label={t("전체 질문 안내")}><p>{t("조건에 맞는 모든 종료 회의를 시간순으로 확인합니다. 휴지통·기록 중인 회의는 제외하며 목록의 텍스트 검색은 적용하지 않습니다. 선택한 개별 회의 질문과는 별개입니다. 답변은 관련 주장 최대 20개로 정리하며, 기록에 없는 완료 여부는 알 수 없음으로 다룹니다.")}</p></HelpDisclosure>
  {error&&<p role="alert">{t("{error} 이전 답변은 유지됩니다.",{error})}</p>}
 </div>}</section>;
}
