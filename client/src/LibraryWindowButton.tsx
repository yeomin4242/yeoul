import React,{useEffect,useState} from 'react';
import {Maximize2,Minimize2} from 'lucide-react';
import {getCurrentWindow} from '@tauri-apps/api/window';
import {useT} from './i18n';

/** Native zoom preserves macOS' previous window bounds when restored. */
export function LibraryWindowButton(){
 const {t}=useT();
 const native=typeof window!=='undefined'&&'__TAURI_INTERNALS__' in window;
 const [expanded,setExpanded]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
 useEffect(()=>{
  if(!native)return;
  let alive=true,dispose:(()=>void)|undefined;
  const current=getCurrentWindow();
  const update=async()=>{const value=await current.isMaximized();if(alive)setExpanded(value);};
  void update().then(()=>current.onResized(()=>void update().catch(()=>{}))).then(unlisten=>{
   if(alive)dispose=unlisten;else unlisten();
  }).catch(()=>{});
  return()=>{alive=false;dispose?.();};
 },[native]);
 if(!native)return null;
 return <div className="library-window-size"><button disabled={busy} aria-label={expanded?t('원래 창 크기로'):t('넓게 보기')} onClick={async()=>{
  if(busy)return;setBusy(true);setError('');
  try{const current=getCurrentWindow();await current.toggleMaximize();setExpanded(await current.isMaximized());}
  catch{setError('창 크기를 바꾸지 못했습니다. 창 가장자리를 끌어 넓혀 주세요.');}finally{setBusy(false);}
 }}>{expanded?<Minimize2 size={16} aria-hidden="true"/>:<Maximize2 size={16} aria-hidden="true"/>}<span>{expanded?t('원래 크기'):t('넓게 보기')}</span></button>{error&&<span role="alert">{t(error)}</span>}</div>;
}
