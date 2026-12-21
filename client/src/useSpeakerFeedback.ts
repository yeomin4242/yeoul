import {useEffect,useReducer} from 'react';
import type {LiveSpeaker} from './transcript';
import {type RecentSpeaker,RECENT_SPEAKER_MS} from './recentSpeakers';
export const LIVE_SPEAKER_MS=2000;
function remaining(value:LiveSpeaker|undefined,limit:number):number {
  if(!value)return 0;
  // A monotonic receipt clock survives system time corrections. Wall time is
  // only a compatibility fallback for pre-existing in-memory observations.
  const monotonic=value.receivedMonotonic;
  if(monotonic!==undefined&&(typeof monotonic!=='number'||!Number.isFinite(monotonic)||monotonic<0))return 0;
  const age=monotonic!==undefined?performance.now()-monotonic:Date.now()-(value.receivedAt??NaN);
  return Number.isFinite(age)&&age>=0&&age<limit?limit-age:0;
}
/** Fresh current speech wins. A distinct past-speech cue has a shorter lifetime. */
export function useSpeakerFeedback(live:LiveSpeaker|undefined,recent:RecentSpeaker|undefined,enabled:boolean):LiveSpeaker|RecentSpeaker|undefined {
  const [,redraw]=useReducer(n=>n+1,0);
  useEffect(()=>{
    if(!enabled)return;
    const deadlines=[live?.active?remaining(live,LIVE_SPEAKER_MS):0,remaining(recent,RECENT_SPEAKER_MS)];
    const timers=deadlines.filter(ms=>ms>0).map(ms=>window.setTimeout(redraw,Math.ceil(ms)));
    const visible=()=>{if(!document.hidden)redraw();};document.addEventListener('visibilitychange',visible);
    return()=>{timers.forEach(id=>window.clearTimeout(id));document.removeEventListener('visibilitychange',visible);};
  },[live,recent,enabled]);
  if(!enabled)return;
  if(live?.active)return remaining(live,LIVE_SPEAKER_MS)>0?live:undefined;
  if(recent&&remaining(recent,RECENT_SPEAKER_MS)>0)return recent;
}
