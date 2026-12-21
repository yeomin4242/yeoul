import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),handlers:new Map<string,Set<(event:{payload:unknown})=>void>>()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn((name,fn)=>{if(!bridge.handlers.has(name))bridge.handlers.set(name,new Set());bridge.handlers.get(name)!.add(fn);return Promise.resolve(()=>bridge.handlers.get(name)?.delete(fn));})}));
import {MeetingSuggestionSettings,MeetingSuggestionBanner,MeetingSuggestionToast,SuggestionState} from './MeetingSuggestions';
const off:SuggestionState={enabled:false,apps:['zoom','teams','slack','webex'],snoozedUntil:0,status:'off',suggestion:null};
const ready:SuggestionState={...off,enabled:true,status:'ready'};
const detected:SuggestionState={...ready,suggestion:{id:'suggestion-1',kind:'start',apps:['zoom']}};
function emit(value:SuggestionState){act(()=>bridge.handlers.get('meeting-suggestion-state')?.forEach(fn=>fn({payload:value})));}
beforeEach(()=>{bridge.invoke.mockReset();bridge.handlers.clear();localStorage.removeItem('yeoul-text-scale');bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='meeting_suggestion_configure'?{...off,...args,status:args.enabled?'ready':'off'}:off));});
afterEach(()=>{cleanup();localStorage.removeItem('yeoul-text-scale');});
describe('meeting suggestions',()=>{
 it('supports Zoom, Teams, Slack, and Webex and saves metadata-only preferences without touching session or credentials',async()=>{
  render(<MeetingSuggestionSettings/>);await screen.findByText('시작 제안 꺼짐');expect(screen.queryByRole('checkbox',{name:'Zoom'})).toBeNull();fireEvent.click(screen.getByRole('checkbox',{name:'회의 시작 시 녹음 알림 받기'}));await screen.findByText('지원 앱의 마이크 사용을 확인하고 있습니다.');
  expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_configure',{enabled:true,apps:['zoom','teams','slack','webex']});
  fireEvent.click(screen.getByRole('checkbox',{name:'Webex'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_configure',{enabled:true,apps:['zoom','teams','slack']}));
  expect(bridge.invoke.mock.calls.some(([name])=>['start_meeting','save_settings','meeting_control','import_local_token'].includes(name))).toBe(false);
 });
 it('previews the notification and labels the example clearly',async()=>{
  bridge.invoke.mockImplementation(name=>Promise.resolve(name==='meeting_suggestion_preview'?{...off,suggestion:{id:'preview-1',kind:'preview',apps:['zoom']}}:off));
  const view=render(<MeetingSuggestionSettings/>);fireEvent.click(screen.getByRole('button',{name:'알림 화면 미리보기'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_preview',{}));view.unmount();
  bridge.invoke.mockResolvedValue({...off,suggestion:{id:'preview-1',kind:'preview',apps:['zoom']}});render(<MeetingSuggestionToast/>);await screen.findByRole('heading',{name:'알림 미리보기'});expect(screen.getByText(/직접 누르기 전에는 녹음하지 않습니다/)).toBeTruthy();expect(screen.queryByRole('button',{name:'15분 뒤 다시 알림'})).toBeNull();
 });
 it('restores the preview opener on return and supports Escape in the notification',async()=>{
  const view=render(<MeetingSuggestionSettings/>);const opener=screen.getByRole('button',{name:'알림 화면 미리보기'});fireEvent.click(opener);act(()=>bridge.handlers.get('show-meeting-suggestion')?.forEach(fn=>fn({payload:{kind:'preview'}})));expect(document.activeElement).toBe(opener);view.unmount();
  bridge.invoke.mockResolvedValue(detected);render(<MeetingSuggestionToast/>);await screen.findByRole('heading',{name:'회의 녹음을 시작할까요?'});fireEvent.keyDown(document,{key:'Escape'});await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_action',{id:'suggestion-1',action:'dismiss'}));
 });
 it('lets a snoozed user explicitly resume the current app selection',async()=>{
  bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='meeting_suggestion_configure'?{...off,...args,status:'ready',snoozedUntil:0}:{...off,enabled:true,status:'snoozed',snoozedUntil:2000000000}));render(<MeetingSuggestionSettings/>);await screen.findByRole('button',{name:'지금 알림 다시 받기'});fireEvent.click(screen.getByRole('button',{name:'지금 알림 다시 받기'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_configure',{enabled:true,apps:['zoom','teams','slack','webex']}));await waitFor(()=>expect(screen.queryByRole('button',{name:'지금 알림 다시 받기'})).toBeNull());
 });
 it('retains the prior choice on a preference write failure',async()=>{
  bridge.invoke.mockImplementation(name=>name==='meeting_suggestion_state'?Promise.resolve(off):Promise.reject(new Error('저장 실패')));render(<MeetingSuggestionSettings/>);fireEvent.click(screen.getByRole('checkbox',{name:'회의 시작 시 녹음 알림 받기'}));await screen.findByRole('alert');expect((screen.getByRole('checkbox',{name:'회의 시작 시 녹음 알림 받기'}) as HTMLInputElement).checked).toBe(false);
 });
 it('offers 1-click Start Recording and Open on the floating Granola-style toast',async()=>{
  bridge.invoke.mockResolvedValue(detected);render(<MeetingSuggestionToast/>);await screen.findByRole('heading',{name:'회의 녹음을 시작할까요?'});expect(screen.getByText('Zoom')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'녹음 시작'}));
  await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_action',{id:'suggestion-1',action:'start'}));
  fireEvent.click(screen.getByRole('button',{name:'여울 열기'}));
  await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_action',{id:'suggestion-1',action:'open'}));
 });
 it('an end prompt explains microphone mute ambiguity and offers Stop Recording or Dismiss',async()=>{
  const end={...detected,suggestion:{...detected.suggestion!,kind:'end' as const,apps:['teams' as const]}};bridge.invoke.mockResolvedValue(end);render(<MeetingSuggestionToast/>);await screen.findByRole('heading',{name:'회의 녹음을 종료할까요?'});expect(screen.getByText(/음소거한 상태일 수도 있습니다/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'녹음 종료'}));
  await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_action',{id:'suggestion-1',action:'stop'}));
  fireEvent.click(screen.getByRole('button',{name:'이번 사용은 건너뛰기'}));
  await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_action',{id:'suggestion-1',action:'dismiss'}));
 });
 it('ignores an older initial state after a newer detector event and preserves a stale-action error',async()=>{
  let resolve!:(value:SuggestionState)=>void;const old=new Promise<SuggestionState>(yes=>{resolve=yes;});bridge.invoke.mockImplementation(name=>name==='meeting_suggestion_state'?old:Promise.reject(new Error('이 제안은 더 이상 유효하지 않습니다.')));render(<MeetingSuggestionToast/>);emit(detected);await screen.findByRole('heading',{name:'회의 녹음을 시작할까요?'});await act(async()=>resolve(off));expect(screen.getByRole('heading',{name:'회의 녹음을 시작할까요?'})).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'제안 닫기'}));await screen.findByRole('alert');expect((screen.getByRole('button',{name:'녹음 시작'}) as HTMLButtonElement).disabled).toBe(false);
 });
 it('triggers one-click recording start or control focus in the banner and snoozes by current proposal ID',async()=>{
  bridge.invoke.mockResolvedValue(detected);const focus=vi.fn();const onStart=vi.fn();render(<MeetingSuggestionBanner active={false} onControlFocus={focus} onStartRecording={onStart}/>);await screen.findByRole('complementary',{name:'회의 자막 제안'});fireEvent.click(screen.getByRole('button',{name:'녹음 시작'}));expect(onStart).toHaveBeenCalledTimes(1);fireEvent.click(screen.getByRole('button',{name:'15분 뒤 다시 알림'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_suggestion_action',{id:'suggestion-1',action:'snooze'}));
 });
 it('suppresses an old start banner while capture is active and shares text scaling across windows',async()=>{
  bridge.invoke.mockResolvedValue(detected);const view=render(<MeetingSuggestionBanner active onControlFocus={()=>{}}/>);await act(async()=>{});expect(screen.queryByRole('complementary')).toBeNull();view.unmount();render(<MeetingSuggestionToast/>);await screen.findByRole('heading',{name:'회의 녹음을 시작할까요?'});act(()=>window.dispatchEvent(new StorageEvent('storage',{key:'yeoul-text-scale',newValue:'200'})));expect(document.documentElement.style.fontSize).toBe('32px');act(()=>window.dispatchEvent(new StorageEvent('storage',{key:'yeoul-text-scale',newValue:'125'})));expect(document.documentElement.style.fontSize).toBe('20px');
 });
});
