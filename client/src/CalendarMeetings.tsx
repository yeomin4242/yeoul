import React,{useEffect,useRef,useState} from 'react';
import {invoke} from '@tauri-apps/api/core';
import {listen} from '@tauri-apps/api/event';
import {CalendarDays,ExternalLink,LoaderCircle,NotebookPen,Play,RefreshCw,Settings2,X,Clock3} from 'lucide-react';
import {useTextScale} from './accessibility';
import {HelpDisclosure} from './ui/HelpDisclosure';
import {archiveRequest} from './ArchiveControls';
import type {Preparation} from './MeetingPreparations';
import {dateLocale,t as translateGlobal,UiLocale,useT} from './i18n';
export interface CalendarEvent {key:string;calendarKey:string;title:string;start:number;end:number;allDay:boolean;joinUrl?:string|null}
interface CalendarState {enabled:boolean;reminders:boolean;calendarKeys:string[]|null;snoozedUntil:number;authorization:string;calendars:{key:string;title:string;source:string}[];events:CalendarEvent[];readAt:number;truncated:boolean;reminder:CalendarEvent|null;error?:string|null}
const empty:CalendarState={enabled:false,reminders:true,calendarKeys:null,snoozedUntil:0,authorization:'not_determined',calendars:[],events:[],readAt:0,truncated:false,reminder:null};
const time=(event:CalendarEvent,locale:UiLocale)=>event.allDay?translateGlobal('종일',undefined,locale):new Date(event.start*1000).toLocaleTimeString(dateLocale(locale),{hour:'2-digit',minute:'2-digit'});
const host=(url:string,locale:UiLocale)=>{try{return new URL(url).hostname;}catch{return translateGlobal('회의 링크',undefined,locale);}};
const day=(event:CalendarEvent,locale:UiLocale)=>new Date(event.start*1000).toLocaleDateString(dateLocale(locale),{month:'long',day:'numeric',weekday:'short'});
function useCalendar(){
 const [state,setState]=useState(empty),[error,setError]=useState(''),[busy,setBusy]=useState(false),revision=useRef(0),alive=useRef(true);
 useEffect(()=>{alive.current=true;let stop:(()=>void)|undefined,disposed=false;const epoch=revision.current;void listen<CalendarState>('calendar-state',event=>{if(!disposed&&event.payload&&typeof event.payload.enabled==='boolean'){revision.current++;setState(event.payload);}}).then(fn=>{if(disposed)fn();else stop=fn;}).catch(()=>{if(!disposed)setError('일정 변경을 확인하지 못했습니다. 새로고침해 주세요.');});
  void invoke<CalendarState>('calendar_state').then(value=>{if(!disposed&&revision.current===epoch&&value&&typeof value.enabled==='boolean')setState(value);}).catch(cause=>{if(!disposed)setError(String(cause));});
  return()=>{disposed=true;alive.current=false;stop?.();};
 },[]);
 const run=async(command:string,args?:Record<string,unknown>)=>{setBusy(true);setError('');const epoch=revision.current;try{const value=await invoke<CalendarState>(command,args);if(alive.current&&epoch===revision.current&&value&&typeof value.enabled==='boolean')setState(value);}catch(cause){if(alive.current)setError(String(cause));}finally{if(alive.current)setBusy(false);}};
 return{state,error,busy,run};
}
/** Creation is CAS=0. A repeat click opens the existing user's preparation; it
 * never overwrites edits just because the external event title/time changed. */
export async function calendarPreparation(key:string):Promise<Preparation>{
 const event=await invoke<CalendarEvent>('calendar_event',{key});
 if(event.key!==key||!/^[a-f0-9]{64}$/.test(key))throw new Error(translateGlobal('선택한 일정을 다시 확인해 주세요.'));
 const id='calendar-'+key;
 const verified=(value:Preparation)=>{if(!value||value.id!==id||!Number.isInteger(value.revision)||value.revision<1||typeof value.title!=='string'||typeof value.agenda!=='string'||!Array.isArray(value.related_meeting_ids))throw new Error(translateGlobal('회의 준비 응답을 확인하지 못했습니다.'));return value;};
 try{return verified(await archiveRequest<Preparation>('save_preparation',{preparation_id:id,expected_revision:0,preparation:{title:event.title||translateGlobal('회의'),scheduled_at:event.start,agenda:'',language:'ko',related_meeting_ids:[]}}));}
 catch(cause){try{return verified(await archiveRequest<Preparation>('get_preparation',{preparation_id:id}));}catch{throw cause;}}
}
export function CalendarMeetings({disabled,onPrepare,onApply,onBusy}:{disabled:boolean;onPrepare:(preparation:Preparation,notice?:string)=>void;onApply?:(preparation:Preparation)=>void;onBusy:(busy:boolean)=>void}){
 const {t,locale}=useT();
 const {state,error,busy,run}=useCalendar(),[creating,setCreating]=useState(''),[copyError,setCopyError]=useState('');const alive=useRef(true);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);useEffect(()=>{onBusy(busy||!!creating);return()=>onBusy(false);},[busy,creating]);
 const prepare=async(event:CalendarEvent,apply=false)=>{if(disabled||busy||creating)return;setCreating(event.key);setCopyError('');try{const result=await calendarPreparation(event.key);if(alive.current){const changed=result.title!==(event.title||t('회의'))||result.scheduled_at!==event.start;const unavailable=result.archived||!!result.started_meeting_id;if(apply&&!changed&&!unavailable)onApply?.(result);else onPrepare(result,changed?t('캘린더 일정이 변경되었습니다. 기존 준비는 유지했으니 제목과 예정 시각을 확인해 주세요.'):unavailable?t('이미 보관하거나 사용한 준비입니다. 연결된 회의를 확인하거나 사본을 만들 수 있습니다.'):undefined);}}catch(cause){if(alive.current)setCopyError(String(cause));}finally{if(alive.current)setCreating('');}};
 const unavailable=!state.enabled?t('캘린더를 연결하면 예정 회의를 볼 수 있습니다.'):state.authorization==='not_determined'||state.authorization==='write_only'?t('예정 회의를 읽으려면 캘린더 접근을 허용해 주세요.'):state.authorization==='denied'||state.authorization==='restricted'?t('시스템 설정 → 개인정보 보호 및 보안 → 캘린더에서 여울을 허용해 주세요.'):state.authorization!=='authorized'?t('캘린더에 접근할 수 없습니다.'):'';
 const locked=busy||!!creating;
 const multipleCalendars=new Set(state.events.map(event=>event.calendarKey)).size>1;
 let previousDay='';
 return <section className="calendar-workspace" aria-label={t("예정 회의")}>
  <div className="calendar-toolbar"><CalendarDays size={20} aria-hidden="true"/>{state.enabled?<button title={t("일정 새로고침")} aria-label={t("일정 새로고침")} disabled={locked} onClick={()=>void run('calendar_refresh')}><RefreshCw size={20} className={busy?'busy-icon':undefined} aria-hidden="true"/></button>:<button className="primary" disabled={locked} onClick={()=>void run('calendar_configure',{enabled:true})}>{busy?<LoaderCircle size={20} className="busy-icon" aria-hidden="true"/>:t('캘린더 연결')}</button>}
  <details className="calendar-settings"><summary title={t("일정 설정")} aria-label={t("일정 설정")}><Settings2 size={20} aria-hidden="true"/></summary><div>{state.enabled&&<><label className="check-label"><input type="checkbox" checked={state.reminders} disabled={locked} onChange={e=>void run('calendar_configure',{enabled:true,reminders:e.target.checked})}/>{t('시작 전 알림')}</label><fieldset disabled={locked}><legend>{t('표시할 캘린더')}</legend>{state.calendars.map(calendar=><label className="check-label" key={calendar.key}><input type="checkbox" checked={state.calendarKeys===null||state.calendarKeys.includes(calendar.key)} onChange={e=>{const selected=state.calendarKeys??state.calendars.map(c=>c.key);void run('calendar_configure',{enabled:true,calendarKeys:e.target.checked?[...selected,calendar.key]:selected.filter(k=>k!==calendar.key)});}}/><span>{calendar.title}{' '}<small>{calendar.source}</small></span></label>)}</fieldset><button disabled={locked} onClick={()=>void run('calendar_configure',{enabled:false})}>{t('연결 해제')}</button></>}<HelpDisclosure label={t("캘린더 연결 안내")}><p>{t('Mac 캘린더에 연결된 계정의 앞으로 7일 일정을 이 Mac에서 조회합니다. macOS는 전체 접근 권한으로 표시하지만 여울은 일정 조회만 사용합니다.')}</p><p>{t('준비 또는 자막 연결을 누르면 선택한 일정의 제목·시각으로 집 서버에 준비를 저장합니다. 이미 작성한 준비는 덮어쓰지 않습니다. 회의 링크는 직접 눌렀을 때 엽니다.')}</p><p>{t('시작 5분 전부터 알림을 표시하며 종일 일정과 자막 진행 중에는 알리지 않습니다.')}</p></HelpDisclosure></div></details></div>
  {unavailable&&<div className="calendar-empty"><p className={!state.enabled?"sr-only":undefined}>{unavailable}</p>{state.enabled&&['not_determined','write_only'].includes(state.authorization)&&<button disabled={locked} onClick={()=>void run('calendar_configure',{enabled:true})}>{t('캘린더 접근 허용')}</button>}</div>}
  {(error||state.error||copyError)&&<p role="alert">{copyError||t(error)||state.error}</p>}
  {state.enabled&&state.authorization==='authorized'&&!state.error&&!state.events.length&&<p className="calendar-empty">{t('표시할 예정 일정이 없습니다.')}</p>}
  <ul className="calendar-events">{state.events.map(event=>{const date=day(event,locale),heading=date!==previousDay;previousDay=date;return <li key={event.key}>{heading&&<h2>{date}</h2>}<article><time dateTime={new Date(event.start*1000).toISOString()}>{time(event,locale)}</time><div className="calendar-event-content"><strong>{event.title||t('제목 없는 회의')}</strong>{multipleCalendars&&<span className="calendar-event-source">{state.calendars.find(c=>c.key===event.calendarKey)?.title}</span>}</div><div className="calendar-event-actions"><button aria-label={t('{title} 준비 열기',{title:event.title})} title={t("회의 준비")} disabled={locked||disabled} onClick={()=>void prepare(event)}>{creating===event.key?<LoaderCircle size={20} className="busy-icon" aria-hidden="true"/>:<NotebookPen size={20} aria-hidden="true"/>}</button>{onApply&&<button aria-label={t('{title} 자막에 연결',{title:event.title})} title={t("언어·입력 확인 후 자막 시작")} disabled={locked||disabled} onClick={()=>void prepare(event,true)}><Play size={20} aria-hidden="true"/></button>}{event.joinUrl&&<button aria-label={t('{title} 회의 링크 열기',{title:event.title})} title={host(event.joinUrl,locale)} disabled={locked} onClick={()=>void run('calendar_open',{key:event.key})}><ExternalLink size={20} aria-hidden="true"/></button>}</div></article></li>;})}</ul>
  {state.truncated&&<p className="notice">{t('앞으로 7일 중 최대 200개 일정만 표시합니다. 캘린더 선택을 줄여 확인해 주세요.')}</p>}
 </section>;
}
export function CalendarReminder({active,onOpen}:{active:boolean;onOpen:()=>void}){const {t,locale}=useT();const {state,run}=useCalendar(),event=state.reminder;if(active||!state.enabled||!event)return null;return <aside className="calendar-reminder" aria-label={t("예정 회의 알림")} aria-live="polite" aria-atomic="true"><CalendarDays size={20} aria-hidden="true"/><button className="calendar-reminder-open" onClick={onOpen}><span>{time(event,locale)}</span><strong>{event.title||t('예정 회의')}</strong></button><button aria-label={t("일정 알림 15분 쉬기")} title={t("15분 쉬기")} onClick={()=>void run('calendar_dismiss',{key:event.key,snooze:true})}><Clock3 size={20} aria-hidden="true"/></button><button aria-label={t("이 일정 알림 닫기")} title={t("이 일정 알림 닫기")} onClick={()=>void run('calendar_dismiss',{key:event.key,snooze:false})}><X size={20} aria-hidden="true"/></button></aside>;}
export function CalendarReminderToast(){
 useTextScale();
 const {t,locale}=useT();
 const {state,busy,run,error}=useCalendar(),event=state.reminder;
 const documentTitle=t('여울 · 예정 회의 알림');
 useEffect(()=>{const before=document.title;document.title=documentTitle;return()=>{document.title=before;};},[documentTitle]);
 const escapeState=useRef({event,busy,run});escapeState.current={event,busy,run};
 useEffect(()=>{const key=(e:KeyboardEvent)=>{const cur=escapeState.current;if(e.key==='Escape'&&!e.isComposing&&cur.event&&!cur.busy){e.preventDefault();void cur.run('calendar_dismiss',{key:cur.event.key,snooze:false});}};document.addEventListener('keydown',key);return()=>document.removeEventListener('keydown',key);},[]);
 return <main className="calendar-toast"><header><CalendarDays size={20} aria-hidden="true"/><span>{t('여울')}</span>{event&&<button aria-label={t("일정 알림 닫기")} disabled={busy} onClick={()=>void run('calendar_dismiss',{key:event.key,snooze:false})}><X size={20} aria-hidden="true"/></button>}</header>{event?<><time dateTime={new Date(event.start*1000).toISOString()}>{time(event,locale)}</time><h1>{event.title||t('예정 회의')}</h1><div><button className="primary" disabled={busy} onClick={()=>void run('calendar_show')}>{t('일정 보기')}</button><button title={t("15분 쉬기")} aria-label={t("일정 알림 15분 쉬기")} disabled={busy} onClick={()=>void run('calendar_dismiss',{key:event.key,snooze:true})}><Clock3 size={20} aria-hidden="true"/></button></div></>:<p>{t('예정된 회의 알림이 없습니다.')}</p>}{error&&<p role="alert">{t(error)}</p>}</main>;
}
