import React from 'react';
import {act,cleanup,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {useSpeakerFeedback} from './useSpeakerFeedback';
import {reducer,initialTranscript,type LiveSpeaker,type ServerEvent} from './transcript';
import {liveSpeakerDescription} from './LiveSpeakerBadge';
import {emptyAnnotations} from './annotations';
const LIVE_MS=2000;
afterEach(()=>{cleanup();vi.useRealTimers();});
const current=(patch:Partial<LiveSpeaker>={}):LiveSpeaker=>({streamId:'current',version:1,observed:16000,input:20000,id:9,active:true,overlap:false,provisional:false,receivedAt:Date.now(),receivedMonotonic:performance.now(),...patch});
function View({live,enabled=true}:{live?:LiveSpeaker;enabled?:boolean}){const shown=useSpeakerFeedback(live,undefined,enabled);return <output data-testid="feedback">{liveSpeakerDescription(shown,emptyAnnotations())}</output>;}
it('expires a stalled active number while the connection remains live',()=>{
 vi.useFakeTimers();render(<View live={current()}/>);expect(screen.getByTestId('feedback').textContent).toBe('화자 9 · 말하는 중');
 act(()=>vi.advanceTimersByTime(LIVE_MS-1));expect(screen.getByTestId('feedback').textContent).toContain('화자 9');
 act(()=>vi.advanceTimersByTime(1));expect(screen.getByTestId('feedback').textContent).toBe('');
});
it('also expires unknown and overlapping activity without inventing a person',()=>{
 vi.useFakeTimers();const {rerender}=render(<View live={current({id:null})}/>);expect(screen.getByTestId('feedback').textContent).toBe('화자를 확인하는 중');act(()=>vi.advanceTimersByTime(LIVE_MS));expect(screen.getByTestId('feedback').textContent).toBe('');
 rerender(<View live={current({id:null,overlap:true})}/>);expect(screen.getByTestId('feedback').textContent).toContain('겹쳐');act(()=>vi.advanceTimersByTime(LIVE_MS));expect(screen.getByTestId('feedback').textContent).toBe('');
});
it('a fresh progressing observation revives the same number and renews only its deadline',()=>{
 vi.useFakeTimers();const {rerender}=render(<View live={current()}/>);act(()=>vi.advanceTimersByTime(LIVE_MS));expect(screen.getByTestId('feedback').textContent).toBe('');
 rerender(<View live={current({version:2,observed:32000,input:36000})}/>);expect(screen.getByTestId('feedback').textContent).toContain('화자 9');act(()=>vi.advanceTimersByTime(LIVE_MS));expect(screen.getByTestId('feedback').textContent).toBe('');
});
it('uses elapsed monotonic time across changes to the wall clock',()=>{
 vi.useFakeTimers();render(<View live={current()}/>);act(()=>{vi.setSystemTime(Date.now()-3600000);vi.advanceTimersByTime(1000);});expect(screen.getByTestId('feedback').textContent).toContain('화자 9');
 act(()=>{vi.setSystemTime(Date.now()+7200000);vi.advanceTimersByTime(1000);});expect(screen.getByTestId('feedback').textContent).toBe('');
});
it('does not turn old, invalid or absent receipt metadata into a new live cue',()=>{
 vi.useFakeTimers();for(const patch of [{receivedAt:undefined,receivedMonotonic:undefined},{receivedAt:NaN,receivedMonotonic:undefined},{receivedMonotonic:NaN},{receivedMonotonic:-1},{receivedMonotonic:performance.now()+1000},{receivedMonotonic:performance.now()-LIVE_MS}]){
 const {unmount}=render(<View live={current(patch)}/>);expect(screen.getByTestId('feedback').textContent).toBe('');unmount();
 }
});
it('retains the deadline across disabling and remounting, and cleans its timer',()=>{
 vi.useFakeTimers();const voice=current();const {rerender,unmount}=render(<View live={voice}/>);act(()=>vi.advanceTimersByTime(1000));rerender(<View live={voice} enabled={false}/>);expect(screen.getByTestId('feedback').textContent).toBe('');act(()=>vi.advanceTimersByTime(1000));rerender(<View live={voice}/>);expect(screen.getByTestId('feedback').textContent).toBe('');unmount();expect(vi.getTimerCount()).toBe(0);
});
const ready:ServerEvent={type:'session.ready',session_id:'s',event_seq:1};
const event=(patch:Partial<ServerEvent>={}):ServerEvent=>({type:'speaker.activity',session_id:'s',event_seq:2,source:'system',stream_id:'current',origin_sample:0,version:1,observed_through_sample:16000,input_through_sample:20000,speaker_id:9,active:true,provisional:false,overlap:false,...patch});
it('records receipt clocks only for accepted source progress, preserving immutable paragraphs',()=>{
 const base=reducer(initialTranscript,{type:'event',event:ready});let s=reducer(base,{type:'event',event:event(),receivedAt:1000,receivedMonotonic:100});expect(s.liveSpeakers?.system.receivedAt).toBe(1000);expect(s.liveSpeakers?.system.receivedMonotonic).toBe(100);expect(s.paragraphs).toBe(base.paragraphs);
 s=reducer(s,{type:'event',event:event({event_seq:3,version:2,input_through_sample:21000}),receivedAt:2000,receivedMonotonic:1100});expect(s.liveSpeakers?.system.receivedAt).toBe(1000);expect(s.liveSpeakers?.system.receivedMonotonic).toBe(100);
 s=reducer(s,{type:'event',event:event({event_seq:4,version:3,observed_through_sample:32000,input_through_sample:36000}),receivedAt:3000,receivedMonotonic:2100});expect(s.liveSpeakers?.system.receivedAt).toBe(3000);
 const voice=s.liveSpeakers?.system;s=reducer(s,{type:'event',event:event({event_seq:5,version:4,source:'mic',observed_through_sample:48000,input_through_sample:52000}),receivedAt:5000,receivedMonotonic:4100});expect(s.liveSpeakers?.system).toBe(voice);
 s=reducer(s,{type:'event',event:event({event_seq:6,version:2}),receivedAt:6000,receivedMonotonic:5100});expect(s.liveSpeakers?.system).toBe(voice);
});
it('malformed event sequence cannot renew activity or poison later progress',()=>{
 let s=reducer(initialTranscript,{type:'event',event:ready});const original=s;
 for(const seq of [NaN,Infinity,0,1e30])expect(reducer(s,{type:'event',event:event({event_seq:seq}),receivedAt:1000})).toBe(original);
 s=reducer(s,{type:'event',event:event(),receivedAt:1000});expect(s.liveSpeakers?.system.id).toBe(9);
});
