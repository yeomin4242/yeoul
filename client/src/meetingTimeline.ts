export interface TimelineCaption {id:string;session_id?:string;source:string;start_sample:number;end_sample:number}
export interface TimelineTrack {id:string;session_id?:string;source:string;first_sample?:number;end_sample?:number}
export interface TimelineScreen {id:string;session_id?:string;session_sample?:number|null}
export interface PlaybackSelection {sessionId:string;source:string;sample:number;sequence:number;play?:boolean}
export function alignedTrack<T extends TimelineTrack>(tracks:T[],selection:PlaybackSelection){return tracks.find(t=>t.session_id===selection.sessionId&&t.source===selection.source&&t.first_sample!=null&&t.end_sample!=null&&selection.sample>=t.first_sample&&selection.sample<t.end_sample);}
export function alignedScreen<T extends TimelineScreen>(screens:T[],sessionId:string,sample:number){return screens.filter(s=>s.session_id===sessionId&&s.session_sample!=null&&s.session_sample<=sample).sort((a,b)=>b.session_sample!-a.session_sample!)[0];}
export function playingCaption<T extends TimelineCaption>(captions:T[],sessionId:string,source:string,sample:number){return captions.find(c=>c.session_id===sessionId&&c.source===source&&sample>=c.start_sample&&sample<c.end_sample);}
