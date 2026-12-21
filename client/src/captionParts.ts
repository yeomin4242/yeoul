import type {Paragraph} from './transcript';
export interface CaptionPart {index:number;text:string;translation:string;start_sample:number;end_sample:number;speaker_id:number|null;speaker_status:string;status:string;translation_scope?:'caption'}
export const partKey=(key:string,index:number)=>`${key}.part.${index}`;
export const belongsToCaption=(key:string,parent:string)=>key===parent||key.startsWith(parent+'.part.');
const statuses=new Set(['translation_pending','ok','empty_translation','truncated','deadline_exceeded','translation_error','cancelled']);
const speakers=new Set(['matched','provisional','uncertain','mixed','unavailable','pending']);
export function readParts(value:unknown,text:string,start:number,end:number):CaptionPart[] {
 if(!Array.isArray(value)||value.length<2||value.length>16||!Number.isSafeInteger(start)||!Number.isSafeInteger(end))return [];
 const whole=value.some(p=>p?.translation_scope==='caption');if(whole&&!value.every(p=>p?.translation_scope==='caption'))return [];
 const parts:CaptionPart[]=[];let previous=start;
 for(const [index,p] of value.entries()){
  if(!p||p.index!==index||typeof p.text!=='string'||!p.text.trim()||typeof p.translation!=='string'||p.translation.length>16384||!Number.isSafeInteger(p.start_sample)||!Number.isSafeInteger(p.end_sample)||!(previous<=p.start_sample&&p.start_sample<=p.end_sample&&p.end_sample<=end)||!(p.speaker_id===null||Number.isSafeInteger(p.speaker_id)&&p.speaker_id>0&&p.speaker_id<=1000000&&p.end_sample>p.start_sample)||!speakers.has(p.speaker_status)||!statuses.has(p.status??'translation_pending')||(p.translation_scope!==undefined&&p.translation_scope!=='caption'))return [];
  parts.push({index,text:p.text,translation:p.translation,start_sample:p.start_sample,end_sample:p.end_sample,speaker_id:p.speaker_id,speaker_status:p.speaker_status,status:p.status??'translation_pending',...(p.translation_scope==='caption'?{translation_scope:'caption' as const}:{})});previous=p.end_sample;
 }
 return parts.map(p=>p.text).join('')===text&&new TextEncoder().encode(JSON.stringify(parts)).length<=131072?parts:[];
}
export function samePartSources(a:CaptionPart[],b:CaptionPart[]){return a.length===b.length&&a.every((p,i)=>p.index===b[i].index&&p.text===b[i].text&&p.start_sample===b[i].start_sample&&p.end_sample===b[i].end_sample&&p.speaker_id===b[i].speaker_id&&p.speaker_status===b[i].speaker_status&&p.translation_scope===b[i].translation_scope);}
export function displayParagraphs(paragraphs:Paragraph[]):Paragraph[]{return paragraphs.flatMap(p=>p.parts?.length&&p.parts[0].translation_scope!=='caption'?p.parts.map(part=>({...p,parts:undefined,parentCaptionKey:p.captionKey,id:part.index===0?p.id:partKey(p.id,part.index),captionKey:partKey(p.captionKey??p.id,part.index),position:part.start_sample,endPosition:part.end_sample,sourceText:part.text,translation:part.translation,speakerId:part.speaker_id,speakerStatus:part.speaker_status,status:p.final?part.status:p.status,pending:!p.final&&part.status==='translation_pending'})): [p]);}
