import React from 'react';
import {act,cleanup,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {reducer,initialTranscript,ServerEvent,LiveSpeaker} from './transcript';
import {RecentSpeaker,RECENT_SPEAKER_MS} from './recentSpeakers';
import {useSpeakerFeedback} from './useSpeakerFeedback';
import {LiveSpeakerBadge,liveSpeakerDescription} from './LiveSpeakerBadge';
import {emptyAnnotations} from './annotations';
afterEach(()=>{cleanup();vi.useRealTimers();});
const ready:ServerEvent={type:'session.ready',session_id:'s',event_seq:1};
const recent=(patch:Partial<ServerEvent>={}):ServerEvent=>({type:'speaker.recent',session_id:'s',event_seq:2,source:'system',stream_id:'slow:1',origin_sample:37,start_sample:37,end_sample:32037,input_through_sample:38000,speaker_id:4,provisional:false,...patch});
const activity=(patch:Partial<ServerEvent>={}):ServerEvent=>({type:'speaker.activity',session_id:'s',event_seq:3,source:'system',stream_id:'fast:1',origin_sample:37,version:1,observed_through_sample:40037,input_through_sample:42000,speaker_id:null,active:false,overlap:false,provisional:false,...patch});
const send=(s:ReturnType<typeof reducer>,event:ServerEvent,receivedAt=Date.now())=>reducer(s,{type:'event',event,receivedAt});
const base=()=>send(initialTranscript,ready);
it('stores a distinct past cue without changing captions or current activity',()=>{
 const s=base(),next=send(s,recent(),1000);expect(next.recentSpeakers?.system.id).toBe(4);expect(next.recentSpeakers?.system.active).toBe(false);expect(next.liveSpeakers).toEqual({});expect(next.paragraphs).toBe(s.paragraphs);
});
it('rejects malformed, short, delayed, muted and wrong-session cues',()=>{
 for(const patch of [{speaker_id:null},{speaker_id:0},{speaker_id:1000001},{origin_sample:38},{start_sample:-1},{end_sample:3000},{input_through_sample:65000},{input_through_sample:32000},{stream_id:'../old'},{provisional:'yes'},{session_id:'other'}])expect(send(base(),recent(patch)).recentSpeakers).toEqual({});
 const muted=reducer(base(),{type:'capture',sources:['mic']});expect(send(muted,recent()).recentSpeakers).toEqual({});expect(reducer(base(),{type:'event',event:recent()}).recentSpeakers).toEqual({});
});
it('current unknown, different or overlapping speech retires a past cue',()=>{
 for(const patch of [{speaker_id:null},{speaker_id:7},{speaker_id:4,overlap:true}]){
  let s=send(base(),recent());s=send(s,activity({active:true,...patch}));expect(s.recentSpeakers?.system).toBeUndefined();s=send(s,activity({event_seq:4,version:2}));expect(s.recentSpeakers?.system).toBeUndefined();
 }
});
it('rejects a late region behind a newer stream or current different speaker',()=>{
 let s=send(base(),activity({event_seq:2,origin_sample:40000,observed_through_sample:44000,input_through_sample:48000}));expect(send(s,recent({event_seq:3})).recentSpeakers).toEqual({});
 s=send(base(),activity({event_seq:2,active:true,speaker_id:9,input_through_sample:38000,observed_through_sample:37000}));expect(send(s,recent({event_seq:3})).recentSpeakers).toEqual({});
});
it('pause, stop, gaps, reset and mute clear cues; another input gap does not',()=>{
 for(const type of ['session.paused','session.finished','speaker.tracking_error','speaker.reset','audio.gap'])expect(send(send(base(),recent()),{type,session_id:'s',event_seq:3}).recentSpeakers).toEqual({});
 let s=send(base(),recent());s=reducer(s,{type:'capture',sources:['mic']});expect(s.recentSpeakers?.system).toBeUndefined();s=send(base(),recent());s=send(s,{type:'audio.gap',source:'mic',session_id:'s',event_seq:3});expect(s.recentSpeakers?.system.id).toBe(4);s=reducer(s,{type:'gap',text:'Disconnected',interrupted:true});expect(s.recentSpeakers).toEqual({});
});
it('new sessions and streams retire cues; duplicate source positions cannot replace one',()=>{
 let s=send(base(),recent());const previous=s.recentSpeakers?.system;s=send(s,recent({event_seq:3,speaker_id:8}));expect(s.recentSpeakers?.system).toBe(previous);s=send(s,activity({event_seq:4}));s=send(s,activity({event_seq:5,stream_id:'fast:2',origin_sample:40037,observed_through_sample:44037,input_through_sample:46000}));expect(s.recentSpeakers?.system).toBeUndefined();s=send(send(base(),recent()),{type:'session.ready',session_id:'new',event_seq:1});expect(s.recentSpeakers).toEqual({});
});
function Feedback({live,recent,enabled=true}:{live?:LiveSpeaker;recent?:RecentSpeaker;enabled?:boolean}){const value=useSpeakerFeedback(live,recent,enabled);return <div><output>{liveSpeakerDescription(value,emptyAnnotations())}</output><LiveSpeakerBadge activity={value} source="system" annotations={emptyAnnotations()}/></div>;}
const cue=():RecentSpeaker=>({streamId:'slow',version:2,origin:0,observed:32000,input:38000,start:0,end:32000,id:4,active:false,provisional:false,overlap:false,phase:'recent',receivedAt:Date.now()});
it('shows a neutral timed cue explicitly described as past speech',()=>{
 vi.useFakeTimers();const {container}=render(<Feedback recent={cue()}/>);expect(screen.getByText('4')).toBeTruthy();expect(screen.getByText('방금 발화 · 화자 4')).toBeTruthy();expect(container.querySelector('.recent .live-origin svg')).toBeTruthy();act(()=>vi.advanceTimersByTime(RECENT_SPEAKER_MS));expect(screen.queryByText('4')).toBeNull();
});
it('prioritizes current unknown speech and hides muted or expired cues',()=>{
 vi.useFakeTimers();const r=cue(),live:LiveSpeaker={streamId:'fast',version:1,observed:40000,input:42000,id:null,active:true,provisional:false,overlap:false,receivedAt:Date.now()};const {rerender}=render(<Feedback recent={r} live={live}/>);expect(screen.queryByText('4')).toBeNull();expect(screen.getByText('화자를 확인하는 중')).toBeTruthy();rerender(<Feedback recent={r} enabled={false}/>);expect(screen.queryByText('4')).toBeNull();rerender(<Feedback recent={{...r,receivedAt:Date.now()-1300}}/>);expect(screen.queryByText('4')).toBeNull();
});

it('malformed cue sequencing cannot poison the current event clock',()=>{const s=base(),next=send(s,recent({event_seq:NaN}));expect(next).toBe(s);expect(send(next,recent()).recentSpeakers?.system.id).toBe(4);});
it('retiring the current session removes its live and recent feedback',()=>{let s=send(base(),recent());s=reducer(s,{type:'retire_sessions',sessions:['s']});expect(s.recentSpeakers).toEqual({});expect(s.liveSpeakers).toEqual({});});
