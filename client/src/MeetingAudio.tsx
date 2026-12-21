import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {alignedTrack,PlaybackSelection} from './meetingTimeline';
import {invoke} from './api';
import {t as translate,useT} from './i18n';
import {AudioLines,ChevronLeft,ChevronRight,Download,LoaderCircle,Trash2,X} from 'lucide-react';
export interface AudioTrack {id:string;session_id?:string;first_sample?:number;end_sample?:number;source:'mic'|'system';ordinal:number;duration_s:number;stored_bytes:number;missing_s:number;status:string}
const clock=(s:number)=>`${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,'0')}`;
interface Clip {wav_base64:string;offset:number;samples:number}
const playbackRates=[1,1.25,1.5,2] as const;
export function MeetingAudio({meetingId,tracks,disabled,onDeleted,selection,onPosition}:{selection?:PlaybackSelection;onPosition?:(sessionId:string,source:string,sample:number)=>void;meetingId:string;tracks:AudioTrack[];disabled:boolean;onDeleted:()=>void}){
 const {t}=useT();
 const [selected,setSelected]=useState<string|null>(null),[offset,setOffset]=useState(0),[url,setUrl]=useState(''),[pending,setPending]=useState(false),[saving,setSaving]=useState(false),[confirm,setConfirm]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[playbackRate,setPlaybackRate]=useState<number>(1);
 const deleteButton=useRef<HTMLButtonElement>(null),cancelButton=useRef<HTMLButtonElement>(null),trackButtons=useRef(new Map<string,HTMLButtonElement>());
 useLayoutEffect(()=>{if(confirm)cancelButton.current?.focus();},[confirm]);
 const epoch=useRef(0),alive=useRef(true),objectUrl=useRef(''),audio=useRef<HTMLAudioElement>(null),autoplay=useRef(false),consumedSelection=useRef('');
 const release=()=>{if(objectUrl.current){URL.revokeObjectURL(objectUrl.current);objectUrl.current='';}setUrl('');};
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;epoch.current++;if(objectUrl.current)URL.revokeObjectURL(objectUrl.current);};},[]);
 useEffect(()=>{if(disabled){epoch.current++;audio.current?.pause();release();setPending(false);setSelected(null);}},[disabled]);
 useEffect(()=>{if(selected&&!tracks.some(item=>item.id===selected)){epoch.current++;audio.current?.pause();release();setSelected(null);setPending(false);}},[tracks,selected]);
 const load=async(track:AudioTrack,start=0,play=false)=>{
  if(disabled||saving)return;
  const id=++epoch.current;audio.current?.pause();release();setSelected(track.id);setOffset(start);setPending(true);setError('');setNotice('');autoplay.current=play;
  try{
   const value=await invoke<Clip>('library_request',{request:{op:'audio_clip',meeting_id:meetingId,track_id:track.id,offset:Math.floor(start*16000)}});
   if(!alive.current||epoch.current!==id)return;
   if(value.offset!==Math.floor(start*16000)||!Number.isInteger(value.samples)||value.samples<1||value.samples>480000||typeof value.wav_base64!=='string'||value.wav_base64.length>1280060)throw new Error(translate('음성 구간을 확인하지 못했습니다.'));
   const raw=atob(value.wav_base64),bytes=Uint8Array.from(raw,c=>c.charCodeAt(0));
   if(bytes.length!==44+value.samples*2||String.fromCharCode(...bytes.slice(0,4))!=='RIFF')throw new Error(translate('음성 파일 형식이 다릅니다.'));
   const next=URL.createObjectURL(new Blob([bytes],{type:'audio/wav'}));objectUrl.current=next;setUrl(next);if(track.session_id)onPosition?.(track.session_id,track.source,(track.first_sample??0)+Math.floor(start*16000));
  }catch(cause){if(alive.current&&epoch.current===id)setError(String(cause));}
  finally{if(alive.current&&epoch.current===id)setPending(false);}
 };
 useEffect(()=>{if(audio.current)audio.current.playbackRate=playbackRate;},[url,playbackRate]);
 const cycleRate=()=>setPlaybackRate(current=>playbackRates[(playbackRates.indexOf(current as typeof playbackRates[number])+1)%playbackRates.length]);
 // WebKit can leave preload=metadata below HAVE_FUTURE_DATA indefinitely;
 // requesting playback starts buffering instead of waiting for canplay.
 useEffect(()=>{
  const media=audio.current;if(!url||disabled||!media||!autoplay.current)return;
  autoplay.current=false;const id=epoch.current;
  const rejected=()=>{if(alive.current&&epoch.current===id&&audio.current===media)setNotice(translate('선택한 구간을 자동으로 재생하지 못했습니다. 음성 재생 버튼을 눌러 주세요.'));};
  try{void Promise.resolve(media.play()).catch(rejected);}catch{rejected();}
 },[url,disabled]);
 useEffect(()=>{if(!selection||disabled||saving)return;const key=JSON.stringify([selection.sequence,selection.sessionId,selection.source,selection.sample]);if(consumedSelection.current===key)return;consumedSelection.current=key;const found=alignedTrack(tracks,selection);if(found)void load(found,Math.max(0,(selection.sample-found.first_sample!)/16000),selection.play??true);else{epoch.current++;audio.current?.pause();release();setSelected(null);setPending(false);setError(translate('이 연결·입력·구간의 원본 음성이 없습니다.'));}},[selection?.sequence,selection?.sessionId,selection?.source,selection?.sample,disabled,saving,tracks]);
 const download=async(track:AudioTrack)=>{
  if(disabled||saving)return;setSaving(true);setError('');setNotice('');
  try{const result=await invoke<{saved:boolean;filename?:string}>('save_recording',{meetingId,trackId:track.id});if(alive.current)setNotice(result.saved?t('{filename} 저장됨',{filename:result.filename??t('WAV 파일')}):t('저장 취소됨'));}
  catch(cause){if(alive.current)setError(String(cause));}finally{if(alive.current)setSaving(false);}
 };
 const remove=async()=>{
  if(disabled||saving)return;setSaving(true);setError('');epoch.current++;audio.current?.pause();release();setPending(false);
  try{await invoke('library_request',{request:{op:'delete_recordings',meeting_id:meetingId}});if(alive.current){setSelected(null);setConfirm(false);onDeleted();}}
  catch(cause){if(alive.current)setError(String(cause));}finally{if(alive.current)setSaving(false);}
 };
 const track=tracks.find(item=>item.id===selected);
 if(!tracks.length&&!selection)return null;
 return <section tabIndex={-1} className="meeting-audio" aria-label={t("회의 원본 음성")}><div className="library-section-heading"><h3><AudioLines size={20} aria-hidden="true"/>{t("원본 음성")}</h3><button ref={deleteButton} title={t("원본 음성 삭제")} aria-label={t("원본 음성 삭제")} disabled={disabled||saving} onClick={()=>setConfirm(true)}><Trash2 size={20} aria-hidden="true"/></button></div>
 <ul className="audio-track-list">{tracks.map(item=><li key={item.id}><button ref={node=>{if(node)trackButtons.current.set(item.id,node);else trackButtons.current.delete(item.id);}} className="audio-track-open" disabled={disabled||saving||pending} aria-pressed={selected===item.id} onClick={()=>void load(item)}><span>{item.source==='mic'?t('마이크'):t('시스템')}{tracks.some(other=>other.ordinal!==item.ordinal)&&` · ${t('연결 {number}',{number:item.ordinal+1})}`}</span>{' '}<small>{clock(item.duration_s)}{item.status!=='completed'?t(' · 중단됨'):''}</small></button><button title={t("WAV 저장")} aria-label={t("{source} 연결 {number} WAV 저장",{source:item.source==='mic'?t('마이크'):t('시스템'),number:item.ordinal+1})} disabled={disabled||saving} onClick={()=>void download(item)}><Download size={20} aria-hidden="true"/></button>{item.missing_s>0&&<span className="audio-gap">{t("누락 {seconds}초 · 재생 시 무음",{seconds:item.missing_s.toFixed(1)})}</span>}</li>)}</ul>
 {track&&<div className="audio-player" tabIndex={-1} onKeyDown={event=>{
  if(event.metaKey||event.ctrlKey||event.altKey||event.nativeEvent.isComposing)return;
  const target=event.target as HTMLElement|null;
  if(target&&['INPUT','TEXTAREA','SELECT','BUTTON'].includes(target.tagName))return;
  const media=audio.current;
  if(event.key===' '&&media){event.preventDefault();if(media.paused)void Promise.resolve(media.play()).catch(()=>{});else media.pause();}
  else if(event.key==='ArrowLeft'&&media){event.preventDefault();media.currentTime=Math.max(0,media.currentTime-5);}
  else if(event.key==='ArrowRight'&&media){event.preventDefault();media.currentTime=Math.min(Number.isFinite(media.duration)?media.duration:30,media.currentTime+5);}
  else if(event.key==='['&&track.duration_s>30&&offset>0&&!disabled&&!pending&&!saving){event.preventDefault();void load(track,Math.max(0,offset-30));}
  else if(event.key===']'&&track.duration_s>30&&offset+30<track.duration_s&&!disabled&&!pending&&!saving){event.preventDefault();void load(track,Math.min(Math.max(0,track.duration_s-1),offset+30));}
 }}><div className="audio-player-heading"><span>{clock(offset)}–{clock(Math.min(offset+30,track.duration_s))} / {clock(track.duration_s)}</span>{track.duration_s>30&&<><button type="button" className="audio-step-button" title={t("30초 이전 구간 · [")} aria-label={t("이전 30초")} disabled={disabled||pending||saving||offset<=0} onClick={()=>void load(track,Math.max(0,offset-30))}><ChevronLeft size={16} aria-hidden="true"/></button><button type="button" className="audio-step-button" title={t("30초 다음 구간 · ]")} aria-label={t("다음 30초")} disabled={disabled||pending||saving||offset+30>=track.duration_s} onClick={()=>void load(track,Math.min(Math.max(0,track.duration_s-1),offset+30))}><ChevronRight size={16} aria-hidden="true"/></button></>}<button type="button" className="audio-speed-button" title={t("재생 속도 변경")} aria-label={t("재생 속도 {rate}배속",{rate:playbackRate})} disabled={saving} onClick={cycleRate}>{playbackRate}x</button><button aria-label={t("음성 재생 닫기")} disabled={saving} onClick={()=>{epoch.current++;audio.current?.pause();release();setSelected(null);setPending(false);trackButtons.current.get(track.id)?.focus();}}><X size={20} aria-hidden="true"/></button></div><label><span className="sr-only">{t("음성 재생 위치")}</span><input aria-label={t("음성 재생 위치")} type="range" aria-valuetext={t("{current} / {total}, 선택 위치부터 30초씩",{current:clock(offset),total:clock(track.duration_s)})} min={0} max={Math.max(0,track.duration_s-1/16000)} step="any" value={offset} disabled={disabled||pending||saving||track.duration_s<=30} onChange={event=>void load(track,Number(event.target.value))}/></label>{url&&<audio ref={audio} aria-label={t("{source} 원본 음성",{source:track.source==='mic'?t('마이크'):t('시스템')})} onTimeUpdate={()=>{if(track.session_id)onPosition?.(track.session_id,track.source,(track.first_sample??0)+Math.floor((offset+(audio.current?.currentTime??0))*16000));}} controls preload="metadata" src={url} onEnded={()=>{if(offset+30<track.duration_s)void load(track,offset+30,true);}} onError={()=>setError(t('음성을 재생하지 못했습니다. WAV로 저장해 확인해 주세요.'))}/>}</div>}
 {(pending||saving)&&<p role="status"><LoaderCircle className="busy-icon" size={20} aria-hidden="true"/>{saving?t('음성 파일 처리 중'):t('음성을 불러오는 중')}</p>}
 {notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
 {confirm&&<div className="library-confirm" role="region" aria-label={t("원본 음성 삭제 확인")}><p>{t("이 회의의 원본 음성을 모두 삭제할까요? 전사·번역·정리본은 유지됩니다. 내려받은 파일과 이전 백업에는 음성이 남습니다.")}</p><div><button ref={cancelButton} disabled={saving} onClick={()=>{setConfirm(false);deleteButton.current?.focus();}}>{t("취소")}</button><button className="library-danger" disabled={disabled||saving} onClick={()=>void remove()}>{t("음성만 삭제")}</button></div></div>}
 <details className="audio-help"><summary>{t("음성 저장 정보")}</summary><p>{t("서버가 수신한 16kHz·모노 PCM을 입력별 WAV로 제공합니다. 재연결은 별도 파일입니다. 재생은 30초씩 불러오며 WAV 저장은 파일 전체를 받습니다. 전사 보관 기간과 별도로 보관되며, 회의 영구 삭제 시 함께 삭제됩니다.")}</p></details>
 </section>;
}
