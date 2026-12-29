import {Check,Download,Copy,LoaderCircle,Save,Camera,FileText,AudioLines,PencilLine,Eye} from "lucide-react";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {Select} from "./ui/Select";
import React,{useEffect,useLayoutEffect,useRef,useState} from "react";
import {invoke} from "@tauri-apps/api/core";
import {archiveRequest} from "./ArchiveControls";
import {dateLocale,useT} from "./i18n";
interface ExportOptions {notes:boolean;transcript:boolean;memo:boolean;screens:boolean}
export interface ExportDocument {filename:string;extension:string;mime:string;content:string;bytes:number;counts:{captions:number;screens:number;notes:boolean;memo:boolean};revisions:{notes:number;metadata:number;annotations:number}}
const labelKeys={markdown:"Markdown (.md)",share_markdown:"공유용 Markdown · Notion/Slack (.md)",text:"텍스트 (.txt)",json:"JSON (.json)",csv:"CSV (.csv)",srt:"자막 (.srt)",vtt:"웹 자막 (.vtt)"};
export function MeetingExport({meetingId,disabled,revisions,showLabel=false}:{showLabel?:boolean;meetingId:string;disabled:boolean;revisions:string}) {
 const {t,locale}=useT();
 const [open,setOpen]=useState(false),[format,setFormat]=useState<keyof typeof labelKeys>("markdown"),[options,setOptions]=useState<ExportOptions>({notes:true,transcript:true,memo:false,screens:false}),[prepared,setPrepared]=useState<ExportDocument|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(""),[notice,setNotice]=useState(""),[copied,setCopied]=useState(false);
 const epoch=useRef(0),alive=useRef(true),preview=useRef<HTMLPreElement>(null),opener=useRef<HTMLButtonElement>(null);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;epoch.current++;};},[]);
 useLayoutEffect(()=>{if(prepared)preview.current?.focus();},[prepared]);
 useEffect(()=>{epoch.current++;setPrepared(null);setError("");setNotice("");setCopied(false);setBusy(false);},[meetingId,revisions]);
 const reset=()=>{epoch.current++;setPrepared(null);setError("");setNotice("");setCopied(false);};
 const close=()=>{reset();setOpen(false);opener.current?.focus();};
 const prepare=async()=>{
  if(disabled||busy||!Object.values(options).some(Boolean))return;
  const task=++epoch.current;setBusy(true);setError("");setNotice("");setCopied(false);setPrepared(null);
  try{const result=await archiveRequest<ExportDocument>("export",{meeting_id:meetingId,format,options});if(alive.current&&task===epoch.current){setPrepared(result);}}
  catch(e){if(alive.current&&task===epoch.current)setError(String(e));}
  finally{if(alive.current&&task===epoch.current)setBusy(false);}
 };
 const deliver=async(copy:boolean)=>{
  if(!prepared||busy||disabled)return;const task=epoch.current;setBusy(true);setError("");setNotice("");setCopied(false);
  try{
   if(copy){await invoke("copy_notes",{text:prepared.content});if(alive.current&&task===epoch.current){setCopied(true);setNotice(t("미리보기 전체 내용을 복사했습니다."));}}
   else {const result=await invoke<{saved:boolean;filename?:string}>("save_meeting_export",{document:{filename:prepared.filename,extension:prepared.extension,content:prepared.content}});if(alive.current&&task===epoch.current)setNotice(result.saved?t("{filename} 파일을 저장했습니다.",{filename:result.filename??prepared.filename}):t("저장을 취소했습니다. 미리보기는 유지됩니다."));}
  }catch(e){if(alive.current&&task===epoch.current)setError(String(e));}
  finally{if(alive.current&&task===epoch.current)setBusy(false);}
 };
 return <section className="meeting-export" aria-label={t("회의 기록 내보내기")}>
  <button title={t("회의 기록 내보내기")} aria-label={t("회의 기록 내보내기")} ref={opener} aria-expanded={open} disabled={busy} onClick={()=>open?close():setOpen(true)}><Download size={20} aria-hidden="true"/>{showLabel&&<span>{t("내보내기")}</span>}</button>
  {open&&<div className="export-panel" onKeyDown={event=>{if(event.key==="Escape"&&!event.nativeEvent.isComposing&&!busy){event.preventDefault();event.stopPropagation();close();}}}>
   {disabled&&<p role="status">{t("회의나 진행 중인 작업을 마치고 수정 내용을 저장한 뒤 내보내 주세요.")}</p>}
   <div className="export-panel-head"><span className="export-panel-label">{t("파일 형식")}</span><HelpDisclosure label={t("내보내기 안내")}><p>{t("현재 저장된 내용을 내보냅니다. 별도 개인 메모 원문과 화면 OCR은 선택한 경우 포함됩니다. 이미지·음성·이전 버전·질문 이력은 포함하지 않습니다.")}</p></HelpDisclosure></div>
   <fieldset disabled={disabled||busy}><legend className="sr-only">{t("파일과 내용")}</legend><Select aria-label={t("내보내기 파일 형식")} value={format} onChange={e=>{const next=e.target.value as keyof typeof labelKeys;reset();setFormat(next);if(next==="srt"||next==="vtt")setOptions(previous=>({...previous,transcript:true}));}}>{Object.entries(labelKeys).map(([value,label])=><option value={value} key={value}>{t(label)}</option>)}</Select>
   <div className="export-content-choices">{([['notes',t('현재 회의록'),t('회의록'),FileText],['transcript',t('원문·번역·화자·중요 표시'),t('자막'),AudioLines],['memo',t('개인 메모'),t('메모'),PencilLine],['screens',t('화면 OCR과 제목'),t('화면'),Camera]] as const).map(([key,label,short,Icon])=><label className="export-content-choice" key={key} title={label}><input type="checkbox" aria-label={label} checked={options[key]} onChange={e=>{reset();setOptions(previous=>({...previous,[key]:e.target.checked}));}}/><Icon size={20} aria-hidden="true"/><span aria-hidden="true">{short}</span></label>)}</div>
   <button className="export-preview-button" title={t("내보내기 미리보기")} aria-label={busy?t("내보내기 준비 중…"):t("내보내기 미리보기")} disabled={!Object.values(options).some(Boolean)} onClick={()=>void prepare()}>{busy?<LoaderCircle size={18} className="busy-icon" aria-hidden="true"/>:<Eye size={20} aria-hidden="true"/>}<span>{busy?t("준비 중…"):t("미리보기")}</span></button></fieldset>
   {prepared&&<div className="export-prepared"><div className="export-file-meta"><span className="export-filename">{prepared.filename}</span><span title={t("{bytes}바이트",{bytes:prepared.bytes.toLocaleString(dateLocale(locale))})}>{Math.max(1,Math.ceil(prepared.bytes/1024)).toLocaleString(dateLocale(locale))} KB</span>{prepared.counts.captions>0&&<span title={t("자막 {count}개",{count:prepared.counts.captions})}><AudioLines size={16} aria-hidden="true"/><span className="sr-only">{t("자막")} </span>{prepared.counts.captions}</span>}{prepared.counts.screens>0&&<span title={t("화면 OCR {count}개",{count:prepared.counts.screens})}><Camera size={16} aria-hidden="true"/><span className="sr-only">{t("화면 OCR")} </span>{prepared.counts.screens}</span>}</div>{prepared.content.length>20000&&<p className="library-help">{t("처음 20,000자만 표시합니다. 저장·복사는 전체 내용입니다.")}</p>}<pre role="region" ref={preview} tabIndex={0} aria-label={t("내보내기 내용 미리보기")}>{prepared.content.slice(0,20000)}</pre><div className="archive-actions"><button className="library-primary" title={t("파일로 저장")} aria-label={t("파일로 저장")} disabled={disabled||busy} onClick={()=>void deliver(false)}><Save size={18} aria-hidden="true"/><span>{t("저장")}</span></button><button title={copied?t("복사됨"):t("전체 내용 복사")} aria-label={t("전체 내용 복사")} data-copied={copied?"true":undefined} disabled={disabled||busy||prepared.bytes>1000000} onClick={()=>void deliver(true)}>{copied?<Check size={18} aria-hidden="true"/>:<Copy size={18} aria-hidden="true"/>}<span>{copied?t("복사됨"):t("복사")}</span></button></div>{prepared.bytes>1000000&&<p className="library-help">{t("1MB를 넘는 내용은 파일로 저장해 주세요.")}</p>}</div>}
   {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
  </div>}
 </section>;
}
