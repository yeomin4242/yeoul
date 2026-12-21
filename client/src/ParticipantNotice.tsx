import React,{useEffect,useRef,useState} from 'react';
import {Check,Copy,MessageSquareText} from 'lucide-react';
import {invoke} from '@tauri-apps/api/core';
import {Select} from './ui/Select';
import {useT} from './i18n';

export const noticeLanguages={ko:'한국어',en:'English',ru:'Русский',vi:'Tiếng Việt',km:'ខ្មែរ',bn:'বাংলা'};
type Language=keyof typeof noticeLanguages;
const wording:Record<Language,{intro:string;transcript:string;screen:string;on:string;off:string}>={
 ko:{intro:'회의 내용을 이해하기 위해 여울로 실시간 전사·번역을 사용합니다. 오디오는 제가 설정한 서버에서 처리됩니다.',transcript:'현재 전사 저장 설정',screen:'화면 변경 캡처 설정',on:'켜짐',off:'꺼짐'},
 en:{intro:'I use Yeoul for live transcription and translation to follow this meeting. Audio is processed on my configured server.',transcript:'Current transcript saving',screen:'Screen-change capture setting',on:'on',off:'off'},
 ru:{intro:'Я использую Yeoul для расшифровки и перевода встречи в реальном времени. Аудио обрабатывается на настроенном мной сервере.',transcript:'Сохранение расшифровки сейчас',screen:'Снимки экрана при изменениях',on:'включено',off:'выключено'},
 vi:{intro:'Tôi dùng Yeoul để chép lời và dịch cuộc họp theo thời gian thực. Âm thanh được xử lý trên máy chủ tôi đã thiết lập.',transcript:'Hiện tại, lưu bản chép lời',screen:'Chụp màn hình khi nội dung thay đổi',on:'bật',off:'tắt'},
 bn:{intro:'এই বৈঠক বুঝতে আমি সরাসরি প্রতিলিপি ও অনুবাদের জন্য Yeoul ব্যবহার করছি। অডিও আমার নির্ধারিত সার্ভারে প্রক্রিয়া করা হয়।',transcript:'বর্তমানে প্রতিলিপি সংরক্ষণ',screen:'পর্দার বিষয়বস্তু বদলালে ছবি তোলা',on:'চালু',off:'বন্ধ'},
 km:{intro:'ខ្ញុំប្រើ Yeoul ដើម្បីបម្លែងសំឡេងជាអត្ថបទ និងបកប្រែកិច្ចប្រជុំនេះក្នុងពេលជាក់ស្ដែង។ សំឡេងត្រូវបានដំណើរការនៅលើម៉ាស៊ីនមេដែលខ្ញុំបានកំណត់។',transcript:'ការរក្សាទុកអត្ថបទបច្ចុប្បន្ន',screen:'ការថតរូបអេក្រង់ពេលមាតិកាផ្លាស់ប្ដូរ',on:'បើក',off:'បិទ'},
};
export function participantNotice(language:Language,saveTranscript:boolean,captureEnabled:boolean,saveAudio=false){
 const audio={ko:'원본 음성 저장',en:'Original audio saving',ru:'Сохранение исходного аудио',vi:'Lưu âm thanh gốc',bn:'মূল অডিও সংরক্ষণ',km:'ការរក្សាទុកសំឡេងដើម'};
 const text=wording[language],ending=language==='bn'?'।':language==='km'?'។':'.';
 return `${text.intro} ${text.transcript}: ${saveTranscript?text.on:text.off}${ending} ${audio[language]}: ${saveTranscript&&saveAudio?text.on:text.off}${ending} ${text.screen}: ${saveTranscript&&captureEnabled?text.on:text.off}${ending}`;
}

export function ParticipantNotice({languages,saveTranscript,captureEnabled,saveAudio=false,unavailable,open,onOpenChange,focusRequest=0}:{languages:string[];saveTranscript:boolean;captureEnabled:boolean;saveAudio?:boolean;unavailable?:string;open:boolean;onOpenChange:(value:boolean)=>void;focusRequest?:number}){
 const {t}=useT();
 const [language,setLanguage]=useState<Language>(()=>languages.find(value=>Object.prototype.hasOwnProperty.call(noticeLanguages,value)) as Language??'ko');
 const [busy,setBusy]=useState(false),[status,setStatus]=useState(''),[error,setError]=useState('');
 const preview=useRef<HTMLParagraphElement>(null),alive=useRef(true),blocked=useRef(unavailable);blocked.current=unavailable;
 const text=participantNotice(language,saveTranscript,captureEnabled,saveAudio),latest=useRef(text);latest.current=text;
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
 useEffect(()=>{setStatus('');setError('');},[text,unavailable]);
 useEffect(()=>{if(!open||focusRequest<=0)return;const timer=window.setTimeout(()=>{preview.current?.focus({preventScroll:true});preview.current?.scrollIntoView?.({block:'center'});},0);return()=>window.clearTimeout(timer);},[open,focusRequest]);
 const copy=async()=>{
  if(busy||unavailable)return;
  setBusy(true);setError('');setStatus('');const copied=text;
  try{await invoke('copy_notes',{text:copied});if(alive.current)setStatus(latest.current===copied&&!blocked.current?'복사됨':'설정이 바뀌었습니다. 최신 안내를 다시 복사해 주세요.');}
  catch(cause){if(alive.current)setError(String(cause));}
  finally{if(alive.current)setBusy(false);}
 };
 return <details className="participant-notice" open={open} onToggle={event=>onOpenChange(event.currentTarget.open)}><summary title={t("참가자 안내 문구")} aria-label={t("참가자 안내 문구")}><MessageSquareText size={20} aria-hidden="true"/><span className="sr-only">{t("참가자 안내 문구")}</span></summary><div hidden={!open}>
  <label>{t("안내 언어")}<Select aria-label={t("참가자 안내 언어")} value={language} onChange={event=>setLanguage(event.target.value as Language)}>{Object.entries(noticeLanguages).map(([code,name])=><option key={code} value={code}>{name}</option>)}</Select></label>
  <p ref={preview} className="participant-notice-preview" role="region" aria-label={t("참가자 안내 문구")} lang={language} tabIndex={0}>{unavailable?'':text}</p>
  {unavailable&&<p role="status">{t(unavailable)}</p>}
  <button disabled={Boolean(unavailable)} aria-disabled={busy||Boolean(unavailable)} aria-busy={busy} data-copied={status==='복사됨'?'true':undefined} onClick={()=>void copy()}>{status==='복사됨'?<Check size={20} aria-hidden="true"/>:<Copy size={20} aria-hidden="true"/>}{t("안내 문구 복사")}</button>
  <p className="notice-delivery-help">{t("복사한 문구는 회의 채팅에 직접 붙여 넣으세요.")}</p>
  <span role="status">{status?t(status):''}</span>{error&&<p role="alert">{error}</p>}
 </div></details>;
}
