import type {LiveSpeaker,ServerEvent,Transcript} from './transcript';
export interface RecentSpeaker extends LiveSpeaker {
  phase:'recent'; receivedAt:number; start:number; end:number;
}
export const RECENT_SPEAKER_MS=1200;
const clock=(x:unknown):x is number=>typeof x==='number'&&Number.isSafeInteger(x)&&x>=0;
export function readRecentSpeaker(state:Transcript,e:ServerEvent,receivedAt?:number,receivedMonotonic?:number):RecentSpeaker|undefined {
  const {source,stream_id:stream,origin_sample:origin,start_sample:start,end_sample:end,input_through_sample:input,speaker_id:id}=e;
  if(state.speakerActivitySuspended||!source||!['mic','system'].includes(source)||state.captureSources&&!state.captureSources.includes(source)||typeof stream!=='string'||!/^[A-Za-z0-9:_-]{1,128}$/.test(stream))return;
  if(!clock(origin)||!clock(start)||!clock(end)||!clock(input)||origin>start||start>=end||end>input||end-start<4000||input-end>32000||!clock(id)||id<1||id>1000000||typeof e.provisional!=='boolean'||typeof receivedAt!=='number'||!Number.isFinite(receivedAt)||receivedAt<0)return;
  const live=state.liveSpeakers?.[source],previous=state.recentSpeakers?.[source];
  if(previous&&(end<=previous.end||input<previous.input)||live&&(end<=(live.origin??0)||input<live.input||live.active&&(live.overlap||live.id!==id)&&live.observed>end))return;
  return {streamId:stream,version:e.event_seq!,origin,observed:end,input,id,active:false,provisional:e.provisional,overlap:false,phase:'recent',receivedAt,receivedMonotonic,start,end};
}
