import React,{ReactNode,useId,useLayoutEffect,useRef,useState} from "react";
import {Languages,MessageCircle,PencilLine,X} from "lucide-react";
import {dialogTabStops,useDialogFocus} from "./accessibility";
import {useT} from "./i18n";
export interface ToolPanel {open:boolean;onClose:()=>void}
export type Tool="memo"|"question"|"compose";
export interface ToolRequest {tool:Tool;sequence:number;returnFocus?:HTMLElement}
export function MeetingWorkbench({memo,question,compose,trailing,error,openRequest,resetKey}:{resetKey?:number;openRequest?:ToolRequest;memo?:(panel:ToolPanel)=>ReactNode;question?:(panel:ToolPanel)=>ReactNode;compose:(panel:ToolPanel)=>ReactNode;trailing?:ReactNode;error?:string}){
 const {t}=useT();
 const [selected,setSelected]=useState<Tool|null>(null),id=useId();
 const returnTarget=useRef<HTMLElement|null>(null);
 const pendingReturn=useRef<HTMLElement|null>(null);
 const buttons=useRef(new Map<Tool,HTMLButtonElement>()),body=useRef<HTMLDivElement>(null);
 const [compact,setCompact]=useState(()=>typeof matchMedia!=="function"||!matchMedia('(min-width: 960px)').matches);
 useLayoutEffect(()=>{if(typeof matchMedia!=="function")return;const query=matchMedia('(min-width: 960px)');const changed=()=>setCompact(!query.matches);query.addEventListener('change',changed);return()=>query.removeEventListener('change',changed);},[]);
 useLayoutEffect(()=>{returnTarget.current=null;pendingReturn.current=null;setSelected(null);},[resetKey]);
 useLayoutEffect(()=>{if(openRequest&&(openRequest.tool==="compose"||openRequest.tool==="memo"&&memo||openRequest.tool==="question"&&question)){returnTarget.current=openRequest.returnFocus??null;setSelected(openRequest.tool);}},[openRequest?.sequence]);
 const close=()=>{pendingReturn.current=returnTarget.current?.isConnected?returnTarget.current:selected?buttons.current.get(selected)??null:null;returnTarget.current=null;setSelected(null);};
 useDialogFocus(body,selected!==null&&compact,close);
 useLayoutEffect(()=>{if(selected===null&&pendingReturn.current){pendingReturn.current.focus({preventScroll:true});pendingReturn.current=null;}},[selected]);
 useLayoutEffect(()=>{if(selected){const panel=body.current?.querySelector<HTMLElement>('[data-tool="'+selected+'"]');const controls=panel?dialogTabStops(panel):[];const input=controls.find(element=>element.tagName==='TEXTAREA')??controls.find(element=>element.tagName==='INPUT');input?.focus({preventScroll:true});}},[selected,openRequest?.sequence,compact]);
 const tools=[...(memo?[{key:"memo" as const,label:t("메모"),title:t("메모·화자·중요 표시"),Icon:PencilLine,render:memo}]:[]),...(question?[{key:"question" as const,label:t("질문"),title:t("회의 중 질문"),Icon:MessageCircle,render:question}]:[]),{key:"compose" as const,label:t("발언 번역"),title:t("발언 준비"),Icon:Languages,render:compose}];
 return <section className="meeting-workbench" aria-label={t("회의 보조 도구")}>
  <div className="workbench-toolbar"><div className="workbench-actions" role="group" aria-label={t("회의 도구")}>{tools.map(({key,label,title,Icon})=><button className="workbench-trigger" key={key} ref={node=>{if(node)buttons.current.set(key,node);else buttons.current.delete(key);}} title={title} aria-label={key==="compose"?label:title} aria-expanded={selected===key} aria-controls={id+key} onClick={event=>{returnTarget.current=null;event.currentTarget.focus();setSelected(value=>value===key?null:key);}}><Icon size={20} aria-hidden="true"/><span className="tool-tooltip" aria-hidden="true">{label}</span></button>)}</div><div className="workbench-trailing">{trailing}</div></div>
  {error&&selected!=="memo"&&<p className="annotation-error" role="alert">{error}</p>}
  <div ref={body} className="workbench-drawer" role={selected===null?undefined:compact?"dialog":"complementary"} aria-modal={compact&&selected!==null?true:undefined} aria-label={t("회의 도구")} tabIndex={-1} hidden={selected===null} onKeyDown={event=>{if(event.key==='Escape'&&!event.defaultPrevented&&!event.nativeEvent.isComposing){event.preventDefault();event.stopPropagation();close();}}}>
   <div className="workbench-heading"><strong>{tools.find(tool=>tool.key===selected)?.label}</strong><button title={t("도구 닫기")} aria-label={t("도구 닫기")} onClick={close}><X size={20} aria-hidden="true"/></button></div>
   <div className="workbench-navigation" role="group" aria-label={t("도구 선택")}>{tools.map(({key,label,title,Icon})=><button key={key} aria-label={key==="compose"?label:title} aria-pressed={selected===key} aria-expanded={selected===key} onClick={()=>setSelected(key)}><Icon size={20} aria-hidden="true"/><span>{label}</span></button>)}</div>
   <div className="workbench-content">{tools.map(({key,render})=><div key={key} id={id+key} data-tool={key} className="workbench-panel" hidden={selected!==key}>{render({open:selected===key,onClose:close})}</div>)}</div>
  </div>
 </section>;
}
