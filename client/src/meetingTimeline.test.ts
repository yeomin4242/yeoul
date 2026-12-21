import {expect,it} from 'vitest';
import {alignedTrack,alignedScreen,playingCaption} from './meetingTimeline';
it('selects same-session same-source audio despite identical reset clocks',()=>{
 const tracks=[{id:'a-mic',session_id:'a',source:'mic',first_sample:16000,end_sample:160000},{id:'b-system',session_id:'b',source:'system',first_sample:16000,end_sample:160000}];
 const selection={sessionId:'b',source:'system',sample:32000,sequence:1};expect(alignedTrack(tracks,selection)?.id).toBe('b-system');expect(alignedTrack(tracks,{...selection,source:'mic'})).toBeUndefined();expect(alignedTrack(tracks,{...selection,sample:0})).toBeUndefined();
});
it('never compares meeting-relative legacy screenshot time to connection samples',()=>{
 const screens=[{id:'wrong-session',session_id:'a',session_sample:32000},{id:'legacy',session_id:'b',elapsed_ms:1000},{id:'b-prior',session_id:'b',session_sample:16000},{id:'b-future',session_id:'b',session_sample:64000}];expect(alignedScreen(screens,'b',32000)?.id).toBe('b-prior');expect(alignedScreen(screens,'b',8000)).toBeUndefined();
});
it('playback tracks text only while that source owns the current sample',()=>{
 const captions=[{id:'a',session_id:'a',source:'mic',start_sample:16000,end_sample:32000},{id:'b',session_id:'b',source:'system',start_sample:16000,end_sample:32000}];expect(playingCaption(captions,'b','system',20000)?.id).toBe('b');expect(playingCaption(captions,'b','system',32000)).toBeUndefined();
});
