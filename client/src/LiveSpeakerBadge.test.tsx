import React from 'react';
import {cleanup,render,screen} from '@testing-library/react';
import {afterEach,expect,it} from 'vitest';
import {reducer,initialTranscript,ServerEvent,LiveSpeaker} from './transcript';
import {emptyAnnotations} from './annotations';
import {LiveSpeakerBadge,liveSpeakerDescription} from './LiveSpeakerBadge';
afterEach(cleanup);
const ready:ServerEvent={type:'session.ready',session_id:'s',event_seq:1};
const activity=(patch:Partial<ServerEvent>={}):ServerEvent=>({type:'speaker.activity',session_id:'s',event_seq:2,source:'system',stream_id:'native:a',version:1,observed_through_sample:16000,input_through_sample:20000,speaker_id:9,active:true,provisional:false,overlap:false,...patch});
const send=(s:ReturnType<typeof reducer>,event:ServerEvent)=>reducer(s,{type:'event',event});
it('tracks live people without changing caption text and rejects old per-stream versions',()=>{
 let s=send(initialTranscript,ready);s=send(s,activity());expect(s.liveSpeakers?.system.id).toBe(9);expect(s.paragraphs).toHaveLength(0);
 s=send(s,activity({event_seq:3,version:1,speaker_id:2}));expect(s.liveSpeakers?.system.id).toBe(9);
 s=send(s,activity({event_seq:4,version:2,observed_through_sample:1000}));expect(s.liveSpeakers?.system.id).toBe(9);
});
it('retires the old input stream and never revives it after a device reset',()=>{
 let s=send(send(initialTranscript,ready),activity());
 s=send(s,activity({event_seq:3,stream_id:'native:b',speaker_id:12,observed_through_sample:32000,input_through_sample:36000}));
 s=send(s,activity({event_seq:4,version:99,speaker_id:9}));expect(s.liveSpeakers?.system.id).toBe(12);
});
it('clears paused, muted and disconnected activity and accepts a new session',()=>{
 let s=send(send(initialTranscript,ready),activity());s=send(s,{type:'session.paused',session_id:'s',event_seq:3});
 s=send(s,activity({event_seq:4,version:2}));expect(s.liveSpeakers?.system).toBeUndefined();
 s=send(s,{type:'session.resumed',session_id:'s',event_seq:5});s=send(s,activity({event_seq:6,version:3}));
 s=reducer(s,{type:'capture',sources:['mic']});expect(s.liveSpeakers?.system.active).toBe(false);
 s=reducer(s,{type:'gap',text:'Disconnected',interrupted:true});s=send(s,activity({event_seq:7,version:4}));expect(s.liveSpeakers?.system).toBeUndefined();
 s=send(s,{type:'session.ready',session_id:'new',event_seq:1});s=send(s,activity({session_id:'new',event_seq:2}));expect(s.liveSpeakers?.system.id).toBe(9);
});
it('rejects malformed identities, clocks and speaker numbers',()=>{
 const base=send(initialTranscript,ready);
 for(const patch of [{version:0},{stream_id:'../old'},{speaker_id:-1},{speaker_id:1000001},{observed_through_sample:21000},{active:'yes'}]){
  const s=send(base,activity(patch));expect(s.liveSpeakers?.system).toBeUndefined();
 }
});
it('replaces the input icon with a compact number, retaining aliases and uncertainty in its description',()=>{
 const a:LiveSpeaker={streamId:'a',version:1,observed:1,input:2,id:9,active:true,provisional:true,overlap:false};
 const annotations={...emptyAnnotations(),aliases:{'9':'지수'}};
 render(<LiveSpeakerBadge source="system" activity={a} annotations={annotations}/>);
 expect(screen.getByText('9')).toBeTruthy();expect(liveSpeakerDescription(a,annotations)).toContain('지수 · 화자 9 · 추정');
 cleanup();render(<LiveSpeakerBadge source="mic" activity={{...a,active:false}} annotations={annotations}/>);expect(screen.queryByText('9')).toBeNull();
});
