import React from 'react';
import {UserRound} from 'lucide-react';
import {useT} from './i18n';
/** The same identity uses the same tone; unknown and mixed voices remain neutral. */
export const speakerTone=(id?:number|null)=>id!=null&&Number.isInteger(id)&&id>0?String((id-1)%6+1):'unknown';
export function SpeakerBadge({speaker,provisional=false,onManage}:{speaker:{id?:number|null;label:string};provisional?:boolean;onManage?:(opener:HTMLButtonElement)=>void}){
 const {t}=useT();
 const label=provisional?t('{label} · 추정',{label:speaker.label}):speaker.label;
 const named=speaker.id!=null&&speaker.label!==t('화자 {id}',{id:speaker.id})&&speaker.label!==`화자 ${speaker.id}`;
 const className=`speaker-number${provisional?' provisional':''}${named?' named':''}`;
 const content=<><UserRound size={14} aria-hidden="true"/>{speaker.label}{provisional&&<small className="speaker-confidence" aria-hidden="true">{t('추정')}</small>}</>;
 return onManage&&speaker.id!=null?<button type="button" data-speaker-tone={speakerTone(speaker.id)} className={className+' speaker-manage'} title={t('{label} · 이름·번호 관리',{label})} aria-label={t('{label} 관리',{label})} onClick={event=>onManage(event.currentTarget)}>{content}</button>:<strong role="img" data-speaker-tone={speakerTone(speaker.id)} className={className} title={label} aria-label={label}>{content}</strong>;
}
