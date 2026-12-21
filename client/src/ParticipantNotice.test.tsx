import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),event:null as null|((e:any)=>void)}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async(_,handler)=>{bridge.event=handler;return()=>{};})}));
import {ParticipantNotice,noticeLanguages} from './ParticipantNotice';
import {SnapshotControls} from './SnapshotControls';
beforeEach(()=>{bridge.invoke.mockReset();bridge.event=null;bridge.invoke.mockResolvedValue(undefined);});afterEach(cleanup);
const props={languages:['ko','en'],saveTranscript:true,captureEnabled:false,open:true,onOpenChange:vi.fn()};

it('previews six languages and copies only the displayed language on an explicit action',async()=>{
 render(<ParticipantNotice {...props}/>);
 for(const language of Object.keys(noticeLanguages)){
  fireEvent.change(screen.getByRole('combobox',{name:'참가자 안내 언어'}),{target:{value:language}});
  const preview=screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement;
  expect(preview.lang).toBe(language);expect(preview.isContentEditable).not.toBe(true);expect(preview.textContent).toMatch(/여울|Yeoul/);expect(preview.textContent).not.toMatch(/undefined|NaN/);
 }
 expect(bridge.invoke).not.toHaveBeenCalled();
 const text=(screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement).textContent;
 fireEvent.click(screen.getByRole('button',{name:'안내 문구 복사'}));await screen.findByText('복사됨');
 expect(bridge.invoke.mock.calls).toEqual([['copy_notes',{text}]]);
});
it('does not promise screen capture when transcript saving is off, and updates after settings change',()=>{
 const view=render(<ParticipantNotice {...props} saveTranscript={false} captureEnabled/>);
 let text=(screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement).textContent;
 expect(text).toContain('현재 전사 저장 설정: 꺼짐. 원본 음성 저장: 꺼짐. 화면 변경 캡처 설정: 꺼짐.');
 view.rerender(<ParticipantNotice {...props} saveTranscript captureEnabled/>);
 text=(screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement).textContent;
 expect(text).toContain('현재 전사 저장 설정: 켜짐. 원본 음성 저장: 꺼짐. 화면 변경 캡처 설정: 켜짐.');
});
it('never labels a stale clipboard copy as the current settings and allows retry after clipboard failure',async()=>{
 let finish!:()=>void;bridge.invoke.mockImplementationOnce(()=>new Promise<void>(resolve=>{finish=resolve;}));
 const view=render(<ParticipantNotice {...props}/>);const copy=screen.getByRole('button',{name:'안내 문구 복사'}) as HTMLButtonElement;copy.focus();fireEvent.click(copy);
 expect(copy.disabled).toBe(false);expect(copy.getAttribute('aria-busy')).toBe('true');expect(document.activeElement).toBe(copy);fireEvent.click(copy);expect(bridge.invoke).toHaveBeenCalledTimes(1);
 view.rerender(<ParticipantNotice {...props} captureEnabled/>);await act(async()=>finish());
 expect(screen.getByText('설정이 바뀌었습니다. 최신 안내를 다시 복사해 주세요.')).toBeTruthy();
 bridge.invoke.mockRejectedValueOnce('clipboard unavailable');fireEvent.click(screen.getByRole('button',{name:'안내 문구 복사'}));await screen.findByRole('alert');
 bridge.invoke.mockResolvedValue(undefined);fireEvent.click(screen.getByRole('button',{name:'안내 문구 복사'}));await screen.findByText('복사됨');expect(screen.queryByRole('alert')).toBeNull();
});
it('waits for known capture settings, honours meeting suppression, and never starts or sends a meeting',async()=>{
 let finish!:(v:any)=>void;bridge.invoke.mockImplementation(name=>name==='screen_capture_state'?new Promise(resolve=>{finish=resolve;}):Promise.resolve());
 render(<SnapshotControls languages={['ko','en']} noticeRequest={1} saveTranscript active/>);
 const copy=await screen.findByRole('button',{name:'안내 문구 복사'});expect((copy as HTMLButtonElement).disabled).toBe(true);
 expect((screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement).textContent).toBe('');
 await act(async()=>finish({enabled:true,mode:'both',state:'waiting',message:'',savedCount:0,droppedCount:0,meetingSuppressed:true}));
 await waitFor(()=>expect((copy as HTMLButtonElement).disabled).toBe(false));
 expect((screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement).textContent).toContain('화면 변경 캡처 설정: 꺼짐.');
 act(()=>bridge.event!({payload:{enabled:true,mode:'both',state:'waiting',message:'',savedCount:0,droppedCount:0,meetingSuppressed:false}}));
 fireEvent.click(copy);await screen.findByText('복사됨');expect(bridge.invoke.mock.calls.map(([name])=>name)).toEqual(['screen_capture_state','copy_notes']);
 expect(bridge.invoke.mock.calls[1][1].text).toContain('화면 변경 캡처 설정: 켜짐.');
});
it('blocks an unknown or failed capture read rather than copying a false off message',async()=>{
 bridge.invoke.mockRejectedValueOnce('state unavailable');render(<SnapshotControls languages={['en','ko']} noticeRequest={1} saveTranscript active={false}/>);
 await screen.findByRole('alert');const copy=screen.getByRole('button',{name:'안내 문구 복사'}) as HTMLButtonElement;expect(copy.disabled).toBe(true);
 expect((screen.getByRole('region',{name:'참가자 안내 문구'}) as HTMLParagraphElement).textContent).toBe('');fireEvent.click(copy);expect(bridge.invoke).toHaveBeenCalledTimes(1);
});
