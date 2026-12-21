import React,{ReactNode,useId,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Search,X} from 'lucide-react';
import {useDialogFocus} from './accessibility';
import {useT} from './i18n';
export interface AppCommand {id:string;title:string;keywords?:string[];icon?:ReactNode;disabledReason?:string;shortcut?:string;run:()=>void}
const normalized=(value:string)=>value.normalize('NFKC').toLocaleLowerCase().trim();
export function CommandPalette({commands,onClose,onSelect}:{commands:AppCommand[];onClose:()=>void;onSelect:(command:AppCommand)=>void}){
 const {t}=useT();
 const [query,setQuery]=useState(''),[activeId,setActiveId]=useState<string|null>(null),id=useId();
 const root=useRef<HTMLElement>(null),nodes=useRef(new Map<string,HTMLElement>());
 useDialogFocus(root,true,onClose);
 const terms=normalized(query).split(/\s+/).filter(Boolean);
 const matches=commands.filter(command=>terms.every(term=>normalized(command.title+' '+(command.keywords??[]).join(' ')).includes(term)));
 const enabled=matches.filter(command=>!command.disabledReason),active=enabled.find(command=>command.id===activeId)??enabled[0];
 useLayoutEffect(()=>{if(active)nodes.current.get(active.id)?.scrollIntoView?.({block:'nearest'});},[active?.id,query]);
 const move=(step:number)=>{if(!enabled.length)return;const index=enabled.findIndex(command=>command.id===active?.id);setActiveId(enabled[(index+step+enabled.length)%enabled.length].id);};
 return createPortal(<div className="modal-backdrop command-backdrop" onClick={event=>{if(event.target===event.currentTarget)onClose();}}><section ref={root} data-command-palette className="command-palette" role="dialog" aria-modal="true" aria-label={t("명령 찾기")}>
  <div className="command-search"><Search size={20} aria-hidden="true"/><input role="combobox" aria-label={t("명령 검색")} aria-autocomplete="list" aria-expanded="true" aria-controls={id+'results'} aria-activedescendant={active?id+active.id:undefined} placeholder={t("명령 검색…")} value={query} onChange={event=>{setQuery(event.target.value);setActiveId(null);}} onKeyDown={event=>{
   if(event.nativeEvent.isComposing)return;
   if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();move(event.key==='ArrowDown'?1:-1);}
   else if(event.key==='Home'&&enabled.length){event.preventDefault();setActiveId(enabled[0].id);}
   else if(event.key==='End'&&enabled.length){event.preventDefault();setActiveId(enabled[enabled.length-1].id);}
   else if(event.key==='Enter'){event.preventDefault();if(active)onSelect(active);}
  }}/><button title={t("닫기 · Esc")} aria-label={t("명령 찾기 닫기")} onClick={onClose}><X size={20} aria-hidden="true"/></button></div>
  <div className="command-results" role="listbox" aria-label={t("사용할 명령")} id={id+'results'}>{matches.map(command=><div key={command.id} ref={node=>{if(node)nodes.current.set(command.id,node);else nodes.current.delete(command.id);}} id={id+command.id} role="option" aria-selected={active?.id===command.id} aria-disabled={Boolean(command.disabledReason)} className="command-option" onMouseMove={()=>{if(!command.disabledReason)setActiveId(command.id);}} onClick={()=>{if(!command.disabledReason)onSelect(command);}}><span className="command-icon" aria-hidden="true">{command.icon}</span><span className="command-label"><strong>{command.title}</strong>{command.disabledReason&&<small>{command.disabledReason}</small>}</span>{command.shortcut&&<kbd aria-hidden="true">{command.shortcut}</kbd>}</div>)}</div>
  {!matches.length&&<p role="status" className="command-empty">{t("일치하는 명령 없음")}</p>}
 </section></div>,document.querySelector('main.window')??document.body);
}
