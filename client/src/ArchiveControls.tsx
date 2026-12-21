import {Rows3,Star,Trash2,ListFilter,History,ChevronDown,Settings2,LoaderCircle} from "lucide-react";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {PersonalContextSnapshot} from "./PersonalContext";
import {Select} from "./ui/Select";
import React,{useEffect,useRef,useState} from "react";
import {invoke} from "./api";
import {NotesDocument} from "./NotesDocument";
import type {NotesFormat} from "./NoteTemplates";
import type {ApiOperation} from "./api.generated";
import {dateLocale,useT} from "./i18n";
export const archiveRequest=<T,>(op:ApiOperation,payload:Record<string,unknown>={})=>invoke<T>("library_request",{request:{op,...payload}});
export interface SearchMatch {kind:string;snippet:string;reference?:string}
export interface ArchiveFields {id:string;title:string;folder?:string;tags?:string[];favorite?:boolean;metadata_revision?:number;notes_revision?:number;trashed_at?:number|null}
export interface LibraryFilters {folder?:string;tag?:string;favorite?:boolean;trash?:boolean;status?:string;date_from?:number;date_to?:number;sort?:string}
export interface Catalog {folders:string[];tags:string[];trash_count:number}
export const emptyCatalog:Catalog={folders:[],tags:[],trash_count:0};
export function ArchiveFilters({value,onChange,catalog}:{value:LibraryFilters;onChange:(next:LibraryFilters)=>void;catalog:Catalog}){
 const {t}=useT();
 const set=(key:keyof LibraryFilters,next:unknown)=>{const copy={...value};if(next===undefined)delete copy[key];else (copy as Record<string,unknown>)[key]=next;onChange(copy);};
 const conditions=Object.entries(value).filter(([key,v])=>!["favorite","trash","sort"].includes(key)&&v!==undefined);
 const date=(text:string,end=false)=>text?new Date(text+(end?"T23:59:59.999":"T00:00:00")).getTime()/1000:undefined;
 const inputDate=(timestamp?:number)=>{if(timestamp===undefined)return "";const d=new Date(timestamp*1000);return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;};
 const labels:Record<string,string>={folder:t("폴더"),tag:t("태그"),status:t("상태"),date_from:t("시작일"),date_to:t("종료일")};
 const display=(key:string,v:unknown)=>key.startsWith("date_")?inputDate(v as number):key==="status"?({completed:t("종료"),interrupted:t("연결 중단"),recording:t("기록 중")}[String(v)]??String(v)):v===""?t("미분류"):String(v);
 return <div className="archive-filters readable-filters">
 <div className="archive-shortcuts" role="group" aria-label={t("회의 분류")}>
 <button title={t("전체 회의")} aria-label={t("전체 회의")} aria-pressed={!value.favorite&&!value.trash} onClick={()=>onChange({})}><Rows3 size={18} aria-hidden="true"/><span>{t("전체")}</span></button>
 <button title={t("즐겨찾기")} aria-label={t("즐겨찾기")} aria-pressed={Boolean(value.favorite)} onClick={()=>onChange({...value,trash:false,favorite:!value.favorite})}><Star size={18} aria-hidden="true"/><span>{t("즐겨찾기")}</span></button>
 <button title={t("휴지통")} aria-label={t("휴지통 ({count})",{count:catalog.trash_count})} aria-pressed={Boolean(value.trash)} onClick={()=>onChange(value.trash?{}:{trash:true})}><Trash2 size={18} aria-hidden="true"/><span>{t("휴지통")}</span>{catalog.trash_count>0&&<span className="disclosure-count" aria-hidden="true">{catalog.trash_count}</span>}</button></div>
 <details className="archive-filter-options"><summary title={t("조건 필터")} aria-label={t("폴더·태그·날짜 필터")}><ListFilter size={18} aria-hidden="true"/><span>{t("필터")}</span>{conditions.length>0&&<span className="filter-count" role="img" aria-label={t("{count}개 조건 적용",{count:conditions.length})}>{conditions.length}</span>}<ChevronDown size={16} aria-hidden="true"/></summary>
 <div className="archive-filter-fields">
 <label><span>{t("폴더")}</span><Select aria-label={t("회의 폴더 필터")} value={value.folder===undefined?"all":JSON.stringify(value.folder)} onChange={e=>set("folder",e.target.value==="all"?undefined:JSON.parse(e.target.value))}><option value="all">{t("모든 폴더")}</option><option value={JSON.stringify("")}>{t("미분류")}</option>{[...new Set([...catalog.folders,...(value.folder?[value.folder]:[])])].map(f=><option key={f} value={JSON.stringify(f)}>{f}</option>)}</Select></label>
 <label><span>{t("태그")}</span><Select aria-label={t("회의 태그 필터")} value={value.tag??""} onChange={e=>set("tag",e.target.value||undefined)}><option value="">{t("모든 태그")}</option>{[...new Set([...catalog.tags,...(value.tag?[value.tag]:[])])].map(tag=><option key={tag} value={tag}>{tag}</option>)}</Select></label>
 <label><span>{t("상태")}</span><Select aria-label={t("회의 상태 필터")} value={value.status??""} onChange={e=>set("status",e.target.value||undefined)}><option value="">{t("모든 상태")}</option><option value="completed">{t("종료")}</option><option value="interrupted">{t("연결 중단")}</option><option value="recording">{t("기록 중")}</option></Select></label>
 <label>{t("시작일")}<input type="date" aria-label={t("회의 검색 시작일")} value={inputDate(value.date_from)} onChange={e=>set("date_from",date(e.target.value))}/></label>
 <label>{t("종료일")}<input type="date" aria-label={t("회의 검색 종료일")} min={inputDate(value.date_from)} value={inputDate(value.date_to)} onChange={e=>set("date_to",date(e.target.value,true))}/></label>
 </div></details>
 <label className="archive-sort"><span>{t("정렬")}</span><Select aria-label={t("회의 정렬")} value={value.sort??"recent"} onChange={e=>set("sort",e.target.value==="recent"?undefined:e.target.value)}><option value="recent">{t("최근 회의순")}</option><option value="oldest">{t("오래된 회의순")}</option><option value="title">{t("제목순")}</option></Select></label>
 {conditions.length>0&&<div className="archive-active-filters" aria-label={t("적용한 필터")}>{conditions.map(([key,v])=><button key={key} aria-label={t("{label} 필터 해제",{label:labels[key]})} onClick={()=>set(key as keyof LibraryFilters,undefined)}>{labels[key]}: {display(key,v)} <span aria-hidden="true">×</span></button>)}<button onClick={()=>onChange({...value,folder:undefined,tag:undefined,status:undefined,date_from:undefined,date_to:undefined})}>{t("조건 초기화")}</button></div>}
 </div>;
}
export function MeetingMetadata({meeting,disabled,onSaved,onDirty}:{meeting:ArchiveFields;disabled:boolean;onSaved:(next:unknown)=>void;onDirty:(dirty:boolean)=>void}){
 const {t}=useT();
 const [title,setTitle]=useState(meeting.title),[folder,setFolder]=useState(meeting.folder??""),[tags,setTags]=useState((meeting.tags??[]).join(", ")),[favorite,setFavorite]=useState(Boolean(meeting.favorite)),[base,setBase]=useState(meeting),[busy,setBusy]=useState(false),[error,setError]=useState("");
 const tagList=tags.split(",").map(tag=>tag.trim()).filter(Boolean);
 const dirty=title!==base.title||folder!==(base.folder??"")||JSON.stringify(tagList)!==JSON.stringify(base.tags??[])||favorite!==Boolean(base.favorite);
 useEffect(()=>{onDirty(dirty);return()=>onDirty(false);},[dirty,onDirty]);
 const save=async()=>{
  setBusy(true);setError("");
  const patch:Record<string,unknown>={};if(title!==base.title)patch.title=title;if(folder!==(base.folder??""))patch.folder=folder;if(JSON.stringify(tagList)!==JSON.stringify(base.tags??[]))patch.tags=tagList;if(favorite!==Boolean(base.favorite))patch.favorite=favorite;
  try{const result=await archiveRequest<ArchiveFields>("update_metadata",{meeting_id:meeting.id,expected_revision:base.metadata_revision??0,patch});setBase(result);setTitle(result.title);setFolder(result.folder??"");setTags((result.tags??[]).join(", "));setFavorite(Boolean(result.favorite));onSaved(result);}
  catch(cause){setError(String(cause));}finally{setBusy(false);}
 };
 const reset=()=>{setTitle(base.title);setFolder(base.folder??"");setTags((base.tags??[]).join(", "));setFavorite(Boolean(base.favorite));setError("");};
 return <details className="meeting-metadata"><summary title={t("회의 정보")} aria-label={t("회의 정보")}><Settings2 size={20} aria-hidden="true"/><span>{t("제목·폴더·즐겨찾기")}</span></summary><form onSubmit={e=>{e.preventDefault();void save();}} onKeyDown={e=>{if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="s"&&!e.nativeEvent.isComposing){e.preventDefault();if(!disabled&&!busy&&dirty&&title.trim())void save();}}}><label>{t("회의 제목")}<input aria-label={t("회의 제목")} maxLength={200} value={title} disabled={disabled||busy} onChange={e=>setTitle(e.target.value)}/></label><label>{t("폴더")}<input aria-label={t("회의 폴더")} maxLength={80} placeholder={t("미분류")} value={folder} disabled={disabled||busy} onChange={e=>setFolder(e.target.value)}/></label><label>{t("태그")}<input aria-label={t("회의 태그")} placeholder={t("쉼표로 구분")} value={tags} disabled={disabled||busy} onChange={e=>setTags(e.target.value)}/></label><label className="check-label"><input type="checkbox" checked={favorite} disabled={disabled||busy} onChange={e=>setFavorite(e.target.checked)}/>{t("즐겨찾기")}</label><div className="archive-actions"><button type="button" disabled={busy||!dirty} onClick={reset}>{t("변경 취소")}</button><button className="library-primary" disabled={disabled||busy||!dirty||!title.trim()}>{busy?t("저장 중…"):t("회의 정보 저장")}</button></div>{error&&<p role="alert">{t("{error} 입력한 내용은 유지됩니다.",{error})}</p>}</form></details>;
}
interface NotesVersion {id:number;revision:number;created_at:number;reason:string;preview?:string;current?:boolean;notes?:string;note_sources?:Record<string,string>;notes_format?:NotesFormat}
export function NotesHistory({meeting,disabled,onRestored,showLabel=false}:{showLabel?:boolean;meeting:ArchiveFields;disabled:boolean;onRestored:(next:unknown)=>void}){
 const {t,locale}=useT();
 const [open,setOpen]=useState(false),[versions,setVersions]=useState<NotesVersion[]>([]),[selected,setSelected]=useState<NotesVersion|null>(null),[loading,setLoading]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState("");const epoch=useRef(0);
 useEffect(()=>{if(!open)return;let alive=true;setLoading(true);setError("");archiveRequest<NotesVersion[]>("notes_history",{meeting_id:meeting.id}).then(v=>{if(alive)setVersions(Array.isArray(v)?v:[]);}).catch(e=>{if(alive)setError(String(e));}).finally(()=>{if(alive)setLoading(false);});return()=>{alive=false;epoch.current++;};},[open,meeting.id,meeting.notes_revision]);
 const preview=async(id:number)=>{const current=++epoch.current;setError("");try{const v=await archiveRequest<NotesVersion>("notes_version",{meeting_id:meeting.id,version_id:id});if(current===epoch.current)setSelected(v);}catch(e){if(current===epoch.current)setError(String(e));}};
 const restore=async()=>{if(!selected)return;setBusy(true);setError("");try{const next=await archiveRequest("restore_version",{meeting_id:meeting.id,version_id:selected.id,expected_revision:meeting.notes_revision??0});onRestored(next);setSelected(null);}catch(e){setError(String(e));}finally{setBusy(false);}};
 return <section className="notes-history"><button title={t("정리본 이력")} aria-label={open?t("정리본 이력 접기"):t("정리본 이력 보기")} aria-expanded={open} onClick={()=>setOpen(!open)}><History size={20} aria-hidden="true"/>{showLabel&&<span>{t("정리본 이력")}</span>}<ChevronDown size={16} aria-hidden="true"/></button>{open&&<div><HelpDisclosure label={t("이력 복원 안내")}><p>{t("최근 30개 버전을 보관합니다. 복원하면 현재 내용을 남기고 새 버전으로 저장합니다.")}</p></HelpDisclosure>{loading?<p className="notes-history-loading" role="status"><LoaderCircle size={18} className="busy-icon" aria-hidden="true"/><span>{t("이전 버전을 불러오는 중…")}</span></p>:versions.length===0&&<p>{t("아직 저장된 이전 버전이 없습니다.")}</p>}<ol>{versions.map(v=><li key={v.id}><button aria-pressed={selected?.id===v.id} disabled={busy} onClick={()=>void preview(v.id)}>{t("버전 {revision}",{revision:v.revision})} · {v.reason}{v.current?t(" · 현재"):""}<span>{new Date(v.created_at*1000).toLocaleString(dateLocale(locale))}</span></button></li>)}</ol>{selected&&<div className="notes-version-preview"><h3>{t("버전 {revision} 미리보기",{revision:selected.revision})}</h3>{selected.notes_format?.template&&<p>{t("당시 템플릿: {name} · 버전 {revision}",{name:selected.notes_format.template.name,revision:selected.notes_format.template.revision})}</p>}<PersonalContextSnapshot value={selected.notes_format?.personal_context} label={t("정리에 참고한 내 정보")}/><NotesDocument text={selected.notes??""}/>{Object.entries(selected.note_sources??{}).map(([id,text])=><details key={id}><summary>{t("당시의 개인 메모 [{id}]",{id})}</summary><p>{text}</p></details>)}<button className="library-primary" disabled={disabled||busy||selected.revision===(meeting.notes_revision??0)} onClick={()=>void restore()}>{busy?t("복원 중…"):t("이 버전으로 복원")}</button></div>}{error&&<p role="alert">{error}</p>}</div>}</section>;
}
