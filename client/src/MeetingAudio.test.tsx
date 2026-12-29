import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
import {MeetingAudio,AudioTrack} from './MeetingAudio';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>bridge);
const events=vi.hoisted(()=>({listeners:new Map<string,(e:{payload:any})=>void>()}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async(name:string,cb:(e:{payload:any})=>void)=>{events.listeners.set(name,cb);return()=>{events.listeners.delete(name);};})}));
const track:AudioTrack={id:'session:mic',source:'mic',ordinal:0,duration_s:61,stored_bytes:1952000,missing_s:0,status:'completed'};
function clip(offset=0){const b=new Uint8Array(32044);b.set([82,73,70,70]);return {wav_base64:btoa(String.fromCharCode(...b)),offset,samples:16000};}
beforeEach(()=>{bridge.invoke.mockReset();vi.stubGlobal('URL',Object.assign(URL,{createObjectURL:vi.fn(()=>'blob:test'),revokeObjectURL:vi.fn()}));vi.spyOn(HTMLMediaElement.prototype,'pause').mockImplementation(()=>{});vi.spyOn(HTMLMediaElement.prototype,'play').mockResolvedValue();});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
it('loads bounded clips, streams whole-file download in native code, revokes media on close',async()=>{
 bridge.invoke.mockImplementation((name)=>Promise.resolve(name==='save_recording'?{saved:true,filename:'meeting.wav'}:clip()));
 render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}}/>);
 fireEvent.click(screen.getByRole('button',{name:'마이크 1:01'}));await screen.findByLabelText('마이크 원본 음성');
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:track.id,offset:0}});
 fireEvent.click(screen.getByRole('button',{name:'마이크 연결 1 WAV 저장'}));await screen.findByText('meeting.wav 저장됨');
 expect(bridge.invoke).toHaveBeenCalledWith('save_recording',{meetingId:'m',trackId:track.id});
 fireEvent.click(screen.getByRole('button',{name:'음성 재생 닫기'}));expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test');
});
it('ignores stale audio after closing and prevents playback during live recording',async()=>{
 let resolve!:(value:any)=>void;bridge.invoke.mockImplementation(()=>new Promise(r=>{resolve=r;}));
 const view=render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}}/>);
 fireEvent.click(screen.getByRole('button',{name:'마이크 1:01'}));fireEvent.click(screen.getByRole('button',{name:'음성 재생 닫기'}));await act(async()=>resolve(clip()));expect(URL.createObjectURL).not.toHaveBeenCalled();
 view.rerender(<MeetingAudio meetingId="m" tracks={[track]} disabled onDeleted={()=>{}}/>);expect((screen.getByRole('button',{name:'마이크 1:01'}) as HTMLButtonElement).disabled).toBe(true);
});
it('requires explicit deletion and keeps transcript outside its mutation',async()=>{
 const deleted=vi.fn();bridge.invoke.mockResolvedValue({});render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={deleted}/>);
 fireEvent.click(screen.getByRole('button',{name:'원본 음성 삭제'}));expect(bridge.invoke).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'음성만 삭제'}));await waitFor(()=>expect(deleted).toHaveBeenCalledOnce());
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'delete_recordings',meeting_id:'m'}});
});
it('names the seek position in time and keeps focus when closing playback or cancelling deletion',async()=>{
 bridge.invoke.mockResolvedValue(clip());render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}}/>);
 const source=screen.getByRole('button',{name:'마이크 1:01'});fireEvent.click(source);await screen.findByLabelText('마이크 원본 음성');
 expect(screen.getByRole('slider').getAttribute('aria-valuetext')).toBe('0:00 / 1:01, 선택 위치부터 30초씩');
 fireEvent.click(screen.getByRole('button',{name:'음성 재생 닫기'}));expect(document.activeElement).toBe(source);
 const remove=screen.getByRole('button',{name:'원본 음성 삭제'});fireEvent.click(remove);expect(document.activeElement).toBe(screen.getByRole('button',{name:'취소'}));
 fireEvent.click(screen.getByRole('button',{name:'취소'}));expect(document.activeElement).toBe(remove);
});
it('seeks selected session from first_sample and accepts an exact offset in a short track',async()=>{
 const one={...track,id:'a:mic',session_id:'a',first_sample:16000,end_sample:80000,duration_s:4};
 const two={...one,id:'b:mic',session_id:'b',ordinal:1};bridge.invoke.mockImplementation((_name,args)=>Promise.resolve(clip(args.request.offset)));
 const view=render(<MeetingAudio meetingId="m" tracks={[one,two]} disabled={false} selection={{sessionId:'b',source:'mic',sample:32000,sequence:1}} onDeleted={()=>{}}/>);
 await screen.findByLabelText('마이크 원본 음성');expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:'b:mic',offset:16000}});const slider=screen.getByRole('slider') as HTMLInputElement;expect(Number(slider.max)).toBeGreaterThan(Number(slider.value));
 view.rerender(<MeetingAudio meetingId="m" tracks={[one]} disabled={false} selection={{sessionId:'b',source:'mic',sample:32000,sequence:2}} onDeleted={()=>{}}/>);await screen.findByText('이 연결·입력·구간의 원본 음성이 없습니다.');expect(screen.queryByLabelText('마이크 원본 음성')).toBeNull();
});
it('retains an unconsumed selection across disabled and saving states and consumes it only once',async()=>{
 const aligned={...track,session_id:'session',first_sample:0,end_sample:976000};let finish!:(value:unknown)=>void;
 bridge.invoke.mockImplementation((name,args)=>name==='save_recording'?new Promise(resolve=>{finish=resolve;}):Promise.resolve(clip(args.request.offset)));
 const selection={sessionId:'session',source:'mic',sample:16000,sequence:1};const view=render(<MeetingAudio meetingId="m" tracks={[aligned]} disabled selection={selection} onDeleted={()=>{}}/>);expect(bridge.invoke).not.toHaveBeenCalled();
 view.rerender(<MeetingAudio meetingId="m" tracks={[aligned]} disabled={false} selection={selection} onDeleted={()=>{}}/>);await screen.findByLabelText('마이크 원본 음성');expect(bridge.invoke).toHaveBeenCalledTimes(1);
 fireEvent.click(screen.getByRole('button',{name:'마이크 연결 1 WAV 저장'}));view.rerender(<MeetingAudio meetingId="m" tracks={[aligned]} disabled={false} selection={{...selection,sample:32000,sequence:2}} onDeleted={()=>{}}/>);expect(bridge.invoke).toHaveBeenCalledTimes(2);
 await act(async()=>finish({saved:false}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledTimes(3));expect(bridge.invoke).toHaveBeenLastCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:track.id,offset:32000}});
 view.rerender(<MeetingAudio meetingId="m" tracks={[aligned]} disabled={false} selection={{...selection,sample:32000,sequence:2}} onDeleted={()=>{}}/>);expect(bridge.invoke).toHaveBeenCalledTimes(3);
});
it('requests timestamp replay on media mount without requiring canplay and consumes intent once',async()=>{
 const play=vi.spyOn(HTMLMediaElement.prototype,'play').mockResolvedValue();bridge.invoke.mockResolvedValue(clip(16000));render(<MeetingAudio meetingId="m" tracks={[{...track,session_id:'session',first_sample:0,end_sample:976000}]} disabled={false} selection={{sessionId:'session',source:'mic',sample:16000,sequence:1,play:true}} onDeleted={()=>{}}/>);const media=await screen.findByLabelText('마이크 원본 음성');await waitFor(()=>expect(play).toHaveBeenCalledOnce());expect(play.mock.instances[0]).toBe(media);fireEvent.loadedMetadata(media);fireEvent.canPlay(media);expect(play).toHaveBeenCalledOnce();
});

it('shows a visible policy-rejection notice while retaining usable manual controls',async()=>{
 const play=vi.mocked(HTMLMediaElement.prototype.play).mockRejectedValue(new DOMException('User gesture required','NotAllowedError'));bridge.invoke.mockResolvedValue(clip(16000));
 render(<MeetingAudio meetingId="m" tracks={[{...track,session_id:'session',first_sample:0,end_sample:976000}]} disabled={false} selection={{sessionId:'session',source:'mic',sample:16000,sequence:1,play:true}} onDeleted={()=>{}}/>);
 await screen.findByText('선택한 구간을 자동으로 재생하지 못했습니다. 음성 재생 버튼을 눌러 주세요.');const media=screen.getByLabelText('마이크 원본 음성') as HTMLAudioElement;expect(media.controls).toBe(true);expect(media.src).toContain('blob:test');expect(play).toHaveBeenCalledOnce();
 fireEvent.canPlay(media);expect(play).toHaveBeenCalledOnce();play.mockResolvedValue();await media.play();expect(play).toHaveBeenCalledTimes(2);
});
it('cycles audio playback speed from 1x through 2x and applies it to the audio element',async()=>{
 bridge.invoke.mockResolvedValue(clip());
 render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}}/>);
 fireEvent.click(screen.getByRole('button',{name:'마이크 1:01'}));
 const media=await screen.findByLabelText('마이크 원본 음성') as HTMLAudioElement;
 const speed=screen.getByRole('button',{name:'재생 속도 1배속'});
 expect(media.playbackRate).toBe(1);
 fireEvent.click(speed);expect(media.playbackRate).toBe(1.25);expect(speed.textContent).toBe('1.25x');
 fireEvent.click(speed);expect(media.playbackRate).toBe(1.5);
 fireEvent.click(speed);expect(media.playbackRate).toBe(2);
 fireEvent.click(speed);expect(media.playbackRate).toBe(1);
});
it('steps forward and backward by 30-second chunks on tracks longer than 30 seconds',async()=>{
 bridge.invoke.mockImplementation((_name,args)=>Promise.resolve(clip(args.request.offset)));
 render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}}/>);
 fireEvent.click(screen.getByRole('button',{name:'마이크 1:01'}));await screen.findByLabelText('마이크 원본 음성');
 const prev=screen.getByRole('button',{name:'이전 30초'}) as HTMLButtonElement;
 const next=screen.getByRole('button',{name:'다음 30초'}) as HTMLButtonElement;
 expect(prev.disabled).toBe(true);expect(next.disabled).toBe(false);
 fireEvent.click(next);
 await waitFor(()=>expect(bridge.invoke).toHaveBeenLastCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:track.id,offset:480000}}));
 expect(prev.disabled).toBe(false);
 fireEvent.click(prev);
 await waitFor(()=>expect(bridge.invoke).toHaveBeenLastCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:track.id,offset:0}}));
});
it('supports Space, ArrowLeft/ArrowRight, and [/] keyboard shortcuts inside the audio player',async()=>{
 bridge.invoke.mockImplementation((_name,args)=>Promise.resolve(clip(args.request.offset)));
 const {container}=render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}}/>);
 fireEvent.click(screen.getByRole('button',{name:'마이크 1:01'}));
 const media=await screen.findByLabelText('마이크 원본 음성') as HTMLAudioElement;
 const player=container.querySelector('.audio-player')!;
 media.currentTime=10;
 fireEvent.keyDown(player,{key:'ArrowLeft'});expect(media.currentTime).toBe(5);
 fireEvent.keyDown(player,{key:'ArrowRight'});expect(media.currentTime).toBe(10);
 fireEvent.keyDown(player,{key:']'});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenLastCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:track.id,offset:480000}}));
 fireEvent.keyDown(player,{key:'['});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenLastCalledWith('library_request',{request:{op:'audio_clip',meeting_id:'m',track_id:track.id,offset:0}}));
});
it('confirms, streams live progress, supports cancel, and offers one-click notes regeneration after re-transcription',async()=>{
 const updated={id:'m',captions:[{id:'C000001',text:'Refined text'}]};
 const onRetranscribed=vi.fn(),onBusy=vi.fn(),onRegenerateNotes=vi.fn();
 let finish!:(v:unknown)=>void;
 bridge.invoke.mockImplementation((cmd:string)=>cmd==='cancel_notes'?Promise.resolve():new Promise(r=>{finish=r;}));
 render(<MeetingAudio meetingId="m" tracks={[track]} disabled={false} onDeleted={()=>{}} onRetranscribed={onRetranscribed} onBusy={onBusy} onRegenerateNotes={onRegenerateNotes}/>);
 const trigger=screen.getByRole('button',{name:'고정밀 재전사'});
 fireEvent.click(trigger);
 expect(bridge.invoke).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'고정밀 재전사 시작'}));
 await waitFor(()=>expect(onBusy).toHaveBeenCalledWith(true));
 await waitFor(()=>expect(events.listeners.has('retranscribe-progress')).toBe(true));
 act(()=>{events.listeners.get('retranscribe-progress')?.({payload:{meeting_id:'m',phase:'translate',completed:4,total:8,percent:85}});});
 await screen.findByText('번역 중 (85%)');
 expect((screen.getByLabelText('고정밀 재전사 진행률') as HTMLProgressElement).value).toBe(85);
 fireEvent.click(screen.getByRole('button',{name:'재전사 취소'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes'));
 await act(async()=>finish(updated));
 await waitFor(()=>expect(onRetranscribed).toHaveBeenCalledWith(updated));
 expect(onBusy).toHaveBeenLastCalledWith(false);
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retranscribe',meeting_id:'m'}});
 await screen.findByText('고정밀 재전사를 완료했습니다.');
 fireEvent.click(screen.getByRole('button',{name:'교정된 전사로 회의록 다시 정리'}));
 expect(onRegenerateNotes).toHaveBeenCalledOnce();
});
it('supports language override, auto notes regeneration, and undo restore after re-transcription',async()=>{
 const updated={id:'m',languages:['ko','vi'],can_undo_retranscribe:true,captions:[{id:'C000001',text:'Refined text'}]};
 const restored={id:'m',languages:['ko','en'],can_undo_retranscribe:false,captions:[{id:'C000000',text:'Original text'}]};
 const onRetranscribed=vi.fn(),onRegenerateNotes=vi.fn();
 bridge.invoke.mockImplementation((_cmd:string,args:any)=>{
  if(args?.request?.op==='retranscribe')return Promise.resolve(updated);
  if(args?.request?.op==='retranscribe_undo')return Promise.resolve(restored);
  return Promise.resolve({});
 });
 const view=render(<MeetingAudio meetingId="m" tracks={[track]} languages={['ko','en']} canUndoRetranscribe={false} disabled={false} onDeleted={()=>{}} onRetranscribed={onRetranscribed} onRegenerateNotes={onRegenerateNotes}/>);
 fireEvent.click(screen.getByRole('button',{name:'고정밀 재전사'}));
 fireEvent.click(screen.getByRole('button',{name:'English'}));
 fireEvent.click(screen.getByRole('button',{name:'Tiếng Việt'}));
 fireEvent.click(screen.getByLabelText('재전사 완료 후 회의록 자동 다시 정리'));
 fireEvent.click(screen.getByRole('button',{name:'고정밀 재전사 시작'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retranscribe',meeting_id:'m',languages:['ko','vi']}}));
 await waitFor(()=>expect(onRetranscribed).toHaveBeenCalledWith(updated));
 await waitFor(()=>expect(onRegenerateNotes).toHaveBeenCalledWith(updated));
 await screen.findByText('고정밀 재전사를 완료했고 회의록을 다시 정리하고 있습니다.');

 view.rerender(<MeetingAudio meetingId="m" tracks={[track]} languages={['ko','vi']} canUndoRetranscribe disabled={false} onDeleted={()=>{}} onRetranscribed={onRetranscribed} onRegenerateNotes={onRegenerateNotes}/>);
 fireEvent.click(screen.getByRole('button',{name:'이전 전사 복원'}));
 fireEvent.click(screen.getByRole('button',{name:'이전 전사로 되돌리기'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retranscribe_undo',meeting_id:'m'}}));
 await waitFor(()=>expect(onRetranscribed).toHaveBeenLastCalledWith(restored));
 await screen.findByText('재전사 이전 전사로 되돌렸습니다.');
});
