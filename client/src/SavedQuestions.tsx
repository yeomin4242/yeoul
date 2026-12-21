import {ActionFeedback} from "./ui/ActionFeedback";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {Copy,EyeOff,LoaderCircle,Pencil,Plus,Star,X} from "lucide-react";
import {Select} from "./ui/Select";
import React,{useEffect,useRef,useState} from "react";
import {archiveRequest} from "./ArchiveControls";
import {t as translate,useT} from "./i18n";
export interface SavedQuestion {id:string;revision:number;builtin:boolean;archived:boolean;name:string;question:string;language:"ko"|"en";usage:"both"|"single"|"multiple";favorite:boolean}
type Content=Pick<SavedQuestion,"name"|"question"|"language"|"usage"|"favorite">;
interface Editor {id:string;revision:number;draft:Content}
let retainedEditor:Editor|null=null;
const identity=()=>"custom-"+Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,"0")).join("");
const copyName=(name:string)=>translate("{name} 사본",{name:Array.from(name).slice(0,76).join("")});
const content=(p:SavedQuestion):Content=>({name:p.name,question:p.question,language:p.language,usage:p.usage,favorite:p.favorite});
export function SavedQuestions({open,onClose,currentQuestion,language,count,disabled,onLoad,onChanged,onEditing}:{open:boolean;onClose:()=>void;currentQuestion:string;language:"ko"|"en";count:number;disabled:boolean;onLoad:(prompt:SavedQuestion)=>void;onChanged:(prompt:SavedQuestion)=>void;onEditing:(editing:boolean)=>void}){
 const {t,locale}=useT();
 const [items,setItems]=useState<SavedQuestion[]>([]),[query,setQuery]=useState(""),[choice,setChoice]=useState(""),[allScopes,setAllScopes]=useState(false),[showHidden,setShowHidden]=useState(false),[editor,setEditorState]=useState<Editor|null>(()=>retainedEditor),[loading,setLoading]=useState(false),[saving,setSaving]=useState(false),[error,setError]=useState(""),[notice,setNotice]=useState(""),[reload,setReload]=useState(0);
 const panel=useRef<HTMLElement>(null),search=useRef<HTMLInputElement>(null),epoch=useRef(0),mounted=useRef(true);
 const setEditor=(next:Editor|null)=>{retainedEditor=next;setEditorState(next);};
 const usable=(p:SavedQuestion)=>p.usage==="both"||(p.usage==="single"&&count===1)||(p.usage==="multiple"&&count>1);
 const selected=items.find(p=>p.id===choice);
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;epoch.current++;onEditing(false);};},[]);
 useEffect(()=>{onEditing(open&&(saving||editor!==null));return()=>onEditing(false);},[open,saving,editor,onEditing]);
 useEffect(()=>{if(!open)return;const task=++epoch.current;setLoading(true);setError("");archiveRequest<SavedQuestion[]>("saved_questions",{include_archived:true}).then(value=>{if(task===epoch.current)setItems(Array.isArray(value)?value:[]);}).catch(e=>{if(task===epoch.current)setError(String(e));}).finally(()=>{if(task===epoch.current)setLoading(false);});search.current?.focus();return()=>{epoch.current++;};},[open,reload]);
 useEffect(()=>{if(open&&editor)panel.current?.querySelector<HTMLInputElement>('.saved-question-editor input')?.focus();},[open,editor?.id]);
 const start=(prompt?:SavedQuestion,copy=false)=>{
  const draft=prompt?{...content(prompt),name:copy||prompt.builtin?copyName(prompt.name):prompt.name}: {name:"",question:currentQuestion,language,usage:"both" as const,favorite:false};
  setEditor({id:!copy&&prompt&&!prompt.builtin?prompt.id:identity(),revision:!copy&&prompt&&!prompt.builtin?prompt.revision:0,draft});setError("");setNotice("");
 };
 const save=async()=>{
  if(!editor||saving||disabled)return;const snapshot=editor;const task=epoch.current;setSaving(true);setError("");
  try{const item=await archiveRequest<SavedQuestion>("save_saved_question",{prompt_id:snapshot.id,expected_revision:snapshot.revision,prompt:snapshot.draft});
   if(retainedEditor&&JSON.stringify(retainedEditor)===JSON.stringify(snapshot))retainedEditor=null;
   if(task!==epoch.current||!mounted.current)return;setItems(old=>[item,...old.filter(p=>p.id!==item.id)]);setChoice(item.id);setEditorState(null);onChanged(item);if(usable(item))onLoad(item);setNotice(usable(item)?t("질문을 저장했습니다."):t("질문을 저장했습니다. 설정한 회의 범위에서 불러올 수 있습니다."));
  }catch(e){if(task===epoch.current)setError(String(e));}finally{if(mounted.current)setSaving(false);}
 };
 const change=async(prompt:SavedQuestion,archived?:boolean)=>{
  const task=epoch.current;setSaving(true);setError("");setNotice("");
  try{const item=await archiveRequest<SavedQuestion>(archived===undefined?"save_saved_question":"archive_saved_question",{prompt_id:prompt.id,expected_revision:prompt.revision,...(archived===undefined?{prompt:{...content(prompt),favorite:!prompt.favorite}}:{archived})});if(task!==epoch.current||!mounted.current)return;setItems(old=>old.map(p=>p.id===item.id?item:p));onChanged(item);if(item.archived&&choice===item.id)setChoice("");setNotice(archived===true?t("질문을 숨겼습니다."):archived===false?t("질문을 다시 표시했습니다."):t("즐겨찾기를 변경했습니다."));}
  catch(e){if(task===epoch.current)setError(String(e));}finally{if(mounted.current)setSaving(false);}
 };
 const update=(patch:Partial<Content>)=>{if(editor)setEditor({...editor,draft:{...editor.draft,...patch}});};
 const needle=query.trim().toLocaleLowerCase();
 const filtered=items.filter(p=>!p.archived&&(allScopes||usable(p))&&(p.name+" "+p.question).toLocaleLowerCase().includes(needle)).sort((a,b)=>Number(b.favorite)-Number(a.favorite)||a.name.localeCompare(b.name,locale));
 if(!open)return null;
 return <section className="saved-questions" aria-label={t("저장한 질문")} ref={panel} onKeyDown={event=>{if(event.key==="Escape"&&!event.nativeEvent.isComposing&&!saving){event.preventDefault();event.stopPropagation();onClose();}}}>
  <div className="saved-question-heading"><h3>{t("저장한 질문")}</h3><button title={t("저장 질문 닫기")} aria-label={t("저장 질문 닫기")} disabled={saving} onClick={onClose}><X size={20} aria-hidden="true"/></button></div>

  <label><span className="sr-only">{t("검색")}</span><input ref={search} placeholder={t("질문 검색")} aria-label={t("저장 질문 검색")} value={query} maxLength={200} onChange={e=>setQuery(e.target.value)}/></label>
  <label className="check-label"><input type="checkbox" checked={allScopes} onChange={e=>setAllScopes(e.target.checked)}/>{t("현재 범위 밖의 질문도 보기")}</label>
  <label><span className="sr-only">{t("질문 선택")}</span><Select aria-label={t("저장 질문 선택")} value={choice} disabled={saving||editor!==null} onChange={e=>{setChoice(e.target.value);setError("");}}><option value="">{t("선택해 주세요")}</option>{filtered.map(p=><option key={p.id} value={p.id}>{p.favorite?"★ ":""}{p.name}{p.builtin?t(" · 기본"):""}</option>)}{choice&&!filtered.some(p=>p.id===choice)&&<option value={choice}>{selected?.name??t("선택한 질문")} · {t("검색 결과 밖")}</option>}</Select></label>
  {loading&&<p className="saved-questions-loading" role="status"><LoaderCircle size={18} className="busy-icon" aria-hidden="true"/><span>{t("저장한 질문을 불러오는 중…")}</span></p>}{!loading&&filtered.length===0&&<p>{t("조건에 맞는 질문이 없습니다.")}</p>}
  {selected&&<div className="saved-question-preview"><h4 className="sr-only">{selected.name}</h4><p className="sr-only">{selected.language==="ko"?t("한국어"):t("영어")} · {selected.usage==="both"?t("한 회의·여러 회의"):selected.usage==="single"?t("한 회의 전용"):t("여러 회의 전용")} · {t("버전 {revision}",{revision:selected.revision})}{selected.archived?t(" · 숨김"):""}</p><p>{selected.question}</p>{!usable(selected)&&<p>{t("현재 선택한 {count}개 회의에서는 사용할 수 없습니다.",{count})}</p>}<div className="archive-actions"><button className="library-primary" disabled={disabled||saving||editor!==null||selected.archived||!usable(selected)} onClick={()=>{onLoad(selected);setNotice(t("질문을 입력칸에 불러왔습니다."));}}>{t("질문 불러오기")}</button><button title={t("사본 만들기")} aria-label={t("사본 만들기")} disabled={disabled||saving||editor!==null} onClick={()=>start(selected,true)}><Copy size={20} aria-hidden="true"/></button>{!selected.builtin&&<><button title={t("질문 편집")} aria-label={t("질문 편집")} disabled={disabled||saving||editor!==null||selected.archived} onClick={()=>start(selected)}><Pencil size={20} aria-hidden="true"/></button><button title={selected.favorite?t("즐겨찾기 해제"):t("즐겨찾기")} aria-label={selected.favorite?t("즐겨찾기 해제"):t("즐겨찾기")} aria-pressed={selected.favorite} disabled={disabled||saving||editor!==null} onClick={()=>void change(selected)}><Star size={20} aria-hidden="true" fill={selected.favorite?"currentColor":"none"}/></button><button title={t("목록에서 숨기기")} aria-label={t("목록에서 숨기기")} disabled={disabled||saving||editor!==null||selected.archived} onClick={()=>void change(selected,true)}><EyeOff size={20} aria-hidden="true"/></button></>}</div></div>}
  <button title={t("현재 입력으로 새 질문")} aria-label={t("현재 입력으로 새 질문")} disabled={disabled||saving||editor!==null} onClick={()=>start()}><Plus size={20} aria-hidden="true"/></button>
  {editor&&<form className="saved-question-editor" aria-label={t("저장 질문 편집")} onSubmit={e=>{e.preventDefault();void save();}} onKeyDown={e=>{if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="s"&&!e.nativeEvent.isComposing){e.preventDefault();if(!disabled&&!saving&&editor.draft.name.trim()&&editor.draft.question.trim())void save();}}}><label>{t("이름")}<input aria-label={t("저장 질문 이름")} maxLength={80} value={editor.draft.name} disabled={disabled||saving} onChange={e=>update({name:e.target.value})}/></label><label>{t("질문 내용")}<textarea aria-label={t("저장 질문 내용")} maxLength={1500} value={editor.draft.question} disabled={disabled||saving} onChange={e=>update({question:e.target.value})}/></label><label>{t("답변 언어")}<Select aria-label={t("저장 질문 언어")} value={editor.draft.language} disabled={disabled||saving} onChange={e=>update({language:e.target.value as "ko"|"en"})}><option value="ko">{t("한국어")}</option><option value="en">{t("영어")}</option></Select></label><label>{t("사용 범위")}<Select aria-label={t("저장 질문 사용 범위")} value={editor.draft.usage} disabled={disabled||saving} onChange={e=>update({usage:e.target.value as Content["usage"]})}><option value="both">{t("한 회의·여러 회의")}</option><option value="single">{t("한 회의 전용")}</option><option value="multiple">{t("여러 회의 전용")}</option></Select></label><label className="check-label"><input type="checkbox" checked={editor.draft.favorite} disabled={disabled||saving} onChange={e=>update({favorite:e.target.checked})}/>{t("즐겨찾기")}</label><div className="archive-actions"><button type="button" disabled={saving} onClick={()=>{setEditor(null);setError("");}}>{t("편집 취소")}</button>{<button type="button" disabled={disabled||saving} onClick={()=>setEditor({id:identity(),revision:0,draft:{...editor.draft,name:copyName(editor.draft.name)}})}>{t("새 사본으로 전환")}</button>}<button className="library-primary" disabled={disabled||saving||!editor.draft.name.trim()||!editor.draft.question.trim()}>{saving?t("저장 중…"):t("질문 저장")}</button></div></form>}
  <button title={t("숨긴 질문")} aria-label={showHidden?t("숨긴 질문 접기"):t("숨긴 질문 보기")} aria-expanded={showHidden} disabled={saving} onClick={()=>setShowHidden(!showHidden)}><EyeOff size={20} aria-hidden="true"/></button>{showHidden&&<ul>{items.filter(p=>p.archived).map(p=><li key={p.id}>{p.name}<button disabled={disabled||saving||editor!==null} onClick={()=>void change(p,false)}>{t("다시 표시")}</button></li>)}{!items.some(p=>p.archived)&&<li>{t("숨긴 질문이 없습니다.")}</li>}</ul>}
  <HelpDisclosure label={t("저장 질문 안내")}><p>{t("불러온 질문을 확인한 뒤 질문하기를 누르세요. 저장 전 편집은 앱 실행 중 유지되어 다시 열어 이어서 편집할 수 있습니다.")}</p></HelpDisclosure>
  <ActionFeedback message={notice} completed={[t("질문을 저장했습니다."), t("질문을 숨겼습니다."), t("질문을 다시 표시했습니다."), t("즐겨찾기를 변경했습니다."), t("질문을 입력칸에 불러왔습니다.")]}/>{error&&<div role="alert"><p>{t("{error} 입력한 내용은 유지됩니다.",{error})}</p><button disabled={saving||loading} onClick={()=>setReload(n=>n+1)}>{t("최신 질문 목록 불러오기")}</button></div>}
 </section>;
}
