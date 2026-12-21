import React,{useEffect,useState} from 'react';
import {Keyboard,LoaderCircle} from 'lucide-react';
import {invoke} from '@tauri-apps/api/core';
import {useT} from './i18n';
interface Bindings{show:string;pause:string;bookmark:string}
export function DesktopShortcuts(){
 const {t}=useT();
 const [value,setValue]=useState<Bindings>({show:'',pause:'',bookmark:''}),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[open,setOpen]=useState(false),[loaded,setLoaded]=useState(false);
 useEffect(()=>{if(!open)return;let alive=true;setLoaded(false);setError('');void invoke<Bindings>('shortcut_settings').then(next=>{if(alive){if(!next||(['show','pause','bookmark'] as const).some(key=>typeof next[key]!=='string'))throw new Error('단축키 설정을 읽지 못했습니다. 다시 열어 주세요.');setValue(next);setLoaded(true);}}).catch(cause=>{if(alive)setError(String(cause));});return()=>{alive=false;};},[open]);
 const save=async()=>{if(!loaded||busy)return;setBusy(true);setError('');setNotice('');try{setValue(await invoke<Bindings>('configure_shortcuts',{value}));setNotice('전역 단축키를 저장했습니다.');}catch(cause){setError(String(cause));}finally{setBusy(false);}};
 const renderError=(msg:string)=>msg.startsWith('Error: ')?`Error: ${t(msg.slice(7))}`:t(msg);
 return <details className="settings-section" onToggle={event=>setOpen(event.currentTarget.open)}><summary><Keyboard size={20} aria-hidden="true"/><span>{t("전역 단축키")}</span></summary><p>{t("다른 앱에서도 사용해요. 비우면 해제돼요.")}</p>{open&&!loaded&&!error&&<p className="shortcuts-loading" role="status"><LoaderCircle size={16} className="busy-icon" aria-hidden="true"/><span>{t("단축키 설정 불러오는 중…")}</span></p>}<form onSubmit={event=>{event.preventDefault();void save();}}>{([['show','자막 창 표시'],['pause','일시 정지·재개'],['bookmark','현재 자막 중요 표시']] as const).map(([key,label])=><label key={key}>{t(label)}<input placeholder={t("예: CommandOrControl+Shift+J")} value={value[key]} maxLength={100} disabled={busy||!loaded} spellCheck={false} onChange={e=>setValue({...value,[key]:e.target.value})}/></label>)}<button className="library-primary" type="submit" disabled={busy||!loaded}>{busy?t('등록 중…'):t('단축키 저장')}</button></form>{notice&&<p role="status">{t(notice)}</p>}{error&&<p role="alert">{renderError(error)}</p>}</details>;
}
