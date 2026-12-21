import {HelpDisclosure} from "./ui/HelpDisclosure";
import {FileUp,Info,LoaderCircle,SlidersHorizontal,Square,X} from "lucide-react";
import {Select} from "./ui/Select";
import React,{useEffect,useRef,useState} from 'react';
import {invoke} from '@tauri-apps/api/core';
import type {ReferenceDocument} from './MeetingContext';
import {useT} from './i18n';
export interface ImportedPage {index:number;label:string;text:string;method:'text'|'ocr'}
export interface ImportedDocument {filename:string;format:string;pages:ImportedPage[];pageCount:number;warnings:string[];characters:number;truncated:boolean;ocrLanguages:string[]}
const normal=(text:string)=>text.normalize('NFKC').replace(/\r\n?/g,'\n').trim();
const filenameTitle=(name:string)=>normal(name.replace(/\.[^.]+$/,'').replace(/[\u0000-\u001f\u007f-\u009f]/g,' '));
const size=(text:string)=>Array.from(normal(text)).length;
const languages:Record<string,string>={ko:'한국어',en:'영어',ru:'러시아어',vi:'베트남어',km:'크메르어',bn:'벵골어'};
export function DocumentImport({locked,remaining,slots,onAdd}:{locked:boolean;remaining:number;slots:number;onAdd:(value:ReferenceDocument)=>void}){
 const {t}=useT();
 const [document,setDocument]=useState<ImportedDocument|null>(null),[ocr,setOcr]=useState(true),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
 const [query,setQuery]=useState(''),[pageIndex,setPageIndex]=useState(1),[title,setTitle]=useState(''),[excerpt,setExcerpt]=useState(''),[origin,setOrigin]=useState('');
 const alive=useRef(true),request=useRef<string|null>(null),isLocked=useRef(locked),accepted=useRef(false),titleEdited=useRef(false),opener=useRef<HTMLButtonElement>(null),preview=useRef<HTMLElement>(null);isLocked.current=locked;
 const allowance=Math.max(0,Math.min(1200,remaining)),excerptSize=size(excerpt),titleSize=size(title);
 const matches=document?.pages.filter(page=>!query||page.text.toLocaleLowerCase().includes(query.toLocaleLowerCase()))??[];
 const page=matches.find(page=>page.index===pageIndex)??matches[0];
 const cancel=()=>{const id=request.current;if(!id)return;request.current=null;setBusy(false);setNotice('파일 읽기를 취소했습니다.');void invoke('cancel_document_import',{requestId:id}).catch(cause=>{if(alive.current)setError(String(cause));});};
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;const id=request.current;request.current=null;if(id)void invoke('cancel_document_import',{requestId:id}).catch(()=>{});};},[]);
 useEffect(()=>{if(locked&&request.current)cancel();},[locked]);
 useEffect(()=>{if(document){preview.current?.scrollIntoView?.({block:'start'});preview.current?.focus({preventScroll:true});}},[document]);
 async function choose(){
  if(request.current||locked||slots<=0||allowance<=0)return;
  const id=crypto.randomUUID();request.current=id;setBusy(true);setError('');setNotice('');
  try{
   const result=await invoke<ImportedDocument|null>('import_reference_document',{requestId:id,ocr});
   if(!alive.current||request.current!==id||isLocked.current)return;
   if(result===null){setNotice('파일 선택을 취소했습니다.');return;}
   if(!result||!Array.isArray(result.pages)||result.pages.length>300||!Array.isArray(result.warnings)||!result.warnings.every(w=>typeof w==='string')||!Array.isArray(result.ocrLanguages)||!result.ocrLanguages.every(l=>typeof l==='string')||typeof result.filename!=='string'||typeof result.format!=='string'||!Number.isInteger(result.pageCount)||result.pageCount<result.pages.length||!Number.isInteger(result.characters)||result.characters<0||result.characters>200000||result.pages.some(p=>typeof p.text!=='string'||typeof p.label!=='string'||!['text','ocr'].includes(p.method)||!Number.isInteger(p.index)))throw new Error(t('파일 읽기 결과를 확인하지 못했습니다.'));
   accepted.current=false;titleEdited.current=false;setDocument(result);setQuery('');setPageIndex(result.pages[0]?.index??1);setExcerpt('');setOrigin('');setTitle(Array.from(filenameTitle(result.filename)).slice(0,80).join(''));
  }catch(cause){if(alive.current&&request.current===id)setError(typeof cause==='string'?cause:cause instanceof Error?cause.message:t('파일을 읽지 못했습니다.'));}
  finally{if(alive.current&&request.current===id){request.current=null;setBusy(false);}}
 }
 function select(text:string){setExcerpt(text);setOrigin(page?.label??'');if(document&&page&&!titleEdited.current){const suffix=document.pageCount>1?' · '+page.label:'';setTitle(Array.from(filenameTitle(document.filename)).slice(0,80-Array.from(suffix).length).join('')+suffix);}setNotice('선택한 내용을 아래에서 확인하고 필요한 부분만 자료에 추가하세요.');}
 const close=()=>{setDocument(null);setExcerpt('');setTitle('');setQuery('');opener.current?.focus();};
 function add(){if(accepted.current||locked||busy||slots<=0||!excerptSize||excerptSize>allowance||!titleSize||titleSize>80)return;accepted.current=true;onAdd({title:normal(title),text:normal(excerpt)});close();setNotice('참고 자료 초안에 추가했습니다. 회의 문맥 저장을 누르고 문맥 참고를 켜면 적용됩니다.');}
 return <section className="document-import" aria-label={t("파일에서 참고 자료 가져오기")}>
  <h3 className="sr-only">{t("파일에서 참고 자료 가져오기")}</h3>
  <div className="document-actions"><button className="document-upload" aria-label={document?t('다른 참고 파일 선택'):t('참고 파일 선택')} title={document?t('다른 참고 파일 선택 · PDF·DOCX·TXT·Markdown'):t('참고 파일 선택 · PDF·DOCX·TXT·Markdown')} ref={opener} disabled={locked||busy||slots<=0||allowance<=0} onClick={()=>void choose()}><FileUp size={20} aria-hidden="true"/></button>{busy&&<button title={t("파일 읽기 취소")} aria-label={t("파일 읽기 취소")} onClick={cancel}><Square size={20} aria-hidden="true"/></button>}<details className="document-options"><summary title={t("파일 읽기 옵션")} aria-label={t("파일 읽기 옵션")}><SlidersHorizontal size={20} aria-hidden="true"/></summary><label className="check-label"><input type="checkbox" checked={ocr} disabled={locked||busy} onChange={event=>setOcr(event.target.checked)}/><span>{t("이미지 PDF 글자 읽기 · 최대 20쪽")}</span></label></details>
  <HelpDisclosure label={t("참고 파일 안내")}><p>{t("PDF·DOCX·TXT·Markdown을 이 Mac에서 읽습니다. 원본 파일은 전송하지 않습니다. 고른 내용은 문맥에 저장하고 문맥 참고를 켜면 다음 회의부터 적용합니다.")}</p><p>{t("자료 {slots}개 추가 가능 · 총 {remaining}자 남음 · 자료당 최대 1,200자",{slots,remaining:Math.max(0,remaining).toLocaleString()})}</p></HelpDisclosure></div>
  {busy&&<p role="status" className="document-import-status" title={t("파일 읽는 중")}><LoaderCircle size={18} className="busy-icon" aria-hidden="true"/><span>{t("파일 선택 또는 문서 읽기 중… OCR에는 시간이 걸릴 수 있습니다.")}</span></p>}
  {document&&<section ref={preview} tabIndex={-1} className="document-preview" aria-label={t("가져온 문서 미리보기")}>
   <div className="document-preview-heading"><h4>{document.filename}</h4><button title={t("문서 미리보기 닫기")} aria-label={t("문서 미리보기 닫기")} disabled={busy} onClick={close}><X size={20} aria-hidden="true"/></button></div><details className="document-file-info"><summary title={t("파일 정보")} aria-label={t("파일 정보")}><Info size={20} aria-hidden="true"/></summary><p>{t("{format} · {read}/{total}쪽 읽음 · 추출 {chars}자",{format:document.format.toUpperCase(),read:document.pages.length,total:document.pageCount,chars:document.characters.toLocaleString()})}{document.truncated?` · ${t('일부 범위만 읽음')}`:''}</p></details>{document.truncated&&<p className="document-warnings">{t("파일의 일부만 읽었습니다.")}</p>}
   {document.warnings.length>0&&<ul className="document-warnings">{document.warnings.map((warning,index)=><li key={index}>{warning}</li>)}</ul>}
   {document.ocrLanguages.length>0&&<details className="document-ocr-info"><summary>{t("OCR 언어")}</summary><p>{t("이 Mac의 OCR 언어: {languages}",{languages:document.ocrLanguages.map(code=>{const base=code.split('-')[0];return languages[base]?t(languages[base]):code;}).join(', ')})}</p>{Object.keys(languages).some(code=>!document.ocrLanguages.some(language=>language.split('-')[0]===code))&&<p>{t("별도 OCR 언어로 지원되지 않는 회의 언어: {languages}. 이미지의 글자가 부정확하거나 빠질 수 있으므로 원본을 확인하거나 텍스트 문서를 이용해 주세요.",{languages:Object.entries(languages).filter(([code])=>!document.ocrLanguages.some(language=>language.split('-')[0]===code)).map(([,name])=>t(name)).join(', ')})}</p>}</details>}
   <label><span className="sr-only">{t("추출 내용 찾기")}</span><input placeholder={t("문서 검색")} type="search" aria-label={t("가져온 문서 검색")} value={query} onChange={event=>setQuery(event.target.value)}/></label>
   <p className="sr-only" role="status">{t("검색과 일치하는 쪽 {count}개",{count:matches.length})}</p>
   {page?<><label><span className="sr-only">{t("읽을 위치")}</span><Select aria-label={t("가져온 문서 쪽")} value={page.index} onChange={event=>setPageIndex(Number(event.target.value))}>{matches.map(p=><option key={p.index} value={p.index}>{p.label}{p.method==='ocr'?' · OCR':''}{!p.text.trim()?` · ${t('읽은 글자 없음')}`:''}</option>)}</Select></label>
   <label><span className="sr-only">{t("추출한 글자 · 드래그하거나 키보드로 필요한 구간 선택")}</span><textarea className="document-full-text" aria-label={t("가져온 문서 전체 글자")} value={page.text} readOnly spellCheck={false} placeholder={t("이 쪽에서 읽은 글자가 없습니다.")} onSelect={event=>{const e=event.currentTarget;if(e.selectionEnd>e.selectionStart)select(e.value.slice(e.selectionStart,e.selectionEnd));}}/></label>
   <button disabled={locked||busy||!page.text.trim()||allowance<=0} onClick={()=>select(Array.from(normal(page.text)).slice(0,allowance).join(''))} aria-label={t("이 위치 앞에서 최대 {allowance}자 선택",{allowance:allowance.toLocaleString()})} title={t("이 위치 앞에서 최대 {allowance}자 선택",{allowance:allowance.toLocaleString()})}>{t("앞부분 선택")}</button></>:<p>{t("일치하는 글자가 없습니다. 다른 검색어로 확인해 주세요.")}</p>}
   <label><span className="sr-only">{t("저장할 자료 제목")}</span><input placeholder={t("자료 제목")} aria-label={t("가져온 자료 제목")} value={title} disabled={locked||busy} onChange={event=>{titleEdited.current=true;setTitle(event.target.value);}}/></label>
   <label><span>{t("선택 내용")}{origin?` · ${origin}`:''}</span><textarea placeholder={t("필요한 문단을 위에서 선택하세요")} aria-label={t("가져온 자료 선택 내용")} value={excerpt} disabled={locked||busy} onChange={event=>setExcerpt(event.target.value)}/></label>
   <p role="status" className="document-selection-count">{t("{selected}/{allowance}자",{selected:excerptSize.toLocaleString(),allowance:allowance.toLocaleString()})}{excerptSize>allowance?` · ${t('필요한 부분만 남겨 주세요.')}`:''}{titleSize>80?` · ${t('제목은 80자 이내여야 합니다.')}`:''}</p>
   <div className="document-actions"><button disabled={locked||busy||slots<=0||!excerptSize||excerptSize>allowance||!titleSize||titleSize>80} onClick={add}>{t("선택한 내용만 자료에 추가")}</button></div>
   <HelpDisclosure label={t("선택 내용 적용 안내")}><p>{t("자료에 추가한 뒤 회의 문맥을 저장하세요. 참고 자료의 내용은 실제 발언이나 결정의 근거로 사용하지 않습니다.")}</p></HelpDisclosure>
  </section>}
  {notice&&<p role="status">{t(notice)}</p>}{error&&<p role="alert">{t(error)}</p>}
 </section>;
}
