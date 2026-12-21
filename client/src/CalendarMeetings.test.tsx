import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),handlers:new Map<string,Function>()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async(name,handler)=>{bridge.handlers.set(name,handler);return()=>bridge.handlers.delete(name);})}));
import {CalendarMeetings,CalendarReminder,CalendarReminderToast,calendarPreparation} from './CalendarMeetings';
const event={key:'a'.repeat(64),calendarKey:'b'.repeat(64),title:'제품 검토',start:1792300000,end:1792303600,allDay:false,joinUrl:'https://teams.microsoft.com/l/meetup-join/example'};
const off={enabled:false,authorization:'not_determined',calendars:[],events:[],readAt:0,truncated:false,reminder:null,calendarKeys:null,reminders:true,snoozedUntil:0};
const on={...off,enabled:true,authorization:'authorized',readAt:1792299900,calendars:[{key:event.calendarKey,title:'업무',source:'검증 계정'}],events:[event],reminder:event};
const prep={id:'calendar-'+event.key,revision:1,title:event.title,scheduled_at:event.start,agenda:'',language:'ko',related_meeting_ids:[],archived:false,started_meeting_id:null};
const props={disabled:false,onPrepare:vi.fn(),onApply:vi.fn(),onBusy:vi.fn()};
beforeEach(()=>{bridge.invoke.mockReset();bridge.handlers.clear();props.onPrepare.mockClear();props.onApply.mockClear();localStorage.clear();bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='calendar_state'?off:name==='calendar_event'?event:name==='library_request'?prep:on));});afterEach(cleanup);
function options(){fireEvent.click(screen.getByLabelText('일정 설정'));}
it('does not query events or request OS access before an explicit connect action',async()=>{
 render(<CalendarMeetings {...props}/>);await screen.findByRole('button',{name:'캘린더 연결'});expect(bridge.invoke.mock.calls.every(([name])=>name==='calendar_state')).toBe(true);
 fireEvent.click(screen.getByRole('button',{name:'캘린더 연결'}));await screen.findByText(event.title);expect(bridge.invoke).toHaveBeenCalledWith('calendar_configure',{enabled:true});expect(bridge.invoke.mock.calls.some(([name])=>name==='start_meeting'||name==='calendar_open')).toBe(false);
});
it('keeps permission denial actionable and disconnects without reading a different calendar',async()=>{
 bridge.invoke.mockResolvedValue({...off,enabled:true,authorization:'denied'});render(<CalendarMeetings {...props}/>);await screen.findByText(/시스템 설정/);options();fireEvent.click(screen.getByRole('button',{name:'연결 해제'}));expect(bridge.invoke).toHaveBeenCalledWith('calendar_configure',{enabled:false});expect(screen.queryByRole('button',{name:/회의 링크 열기/})).toBeNull();
});
it('selects zero calendars explicitly and opens links only on an explicit click',async()=>{
 bridge.invoke.mockImplementation(name=>Promise.resolve(name==='calendar_state'?on:off));render(<CalendarMeetings {...props}/>);await screen.findByText(event.title);options();fireEvent.click(screen.getByRole('checkbox',{name:'업무 검증 계정'}));expect(bridge.invoke).toHaveBeenCalledWith('calendar_configure',{enabled:true,calendarKeys:[]});
});
it('preserves an existing preparation after an ambiguous create result and never overwrites edits',async()=>{
 const edited={...prep,revision:4,title:'내가 수정한 제목',agenda:'내 아젠다'};
 bridge.invoke.mockImplementation((name,args)=>name==='calendar_event'?Promise.resolve(event):args.request.op==='save_preparation'?Promise.reject('revision conflict or response lost'):Promise.resolve(edited));
 expect(await calendarPreparation(event.key)).toEqual(edited);expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'save_preparation',preparation_id:prep.id,expected_revision:0,preparation:expect.objectContaining({title:event.title,scheduled_at:event.start,agenda:''})}});expect(bridge.invoke.mock.calls.filter(([,args])=>args?.request?.op==='save_preparation')).toHaveLength(1);
});
it('refreshes a selected event before copying and does not apply an outdated or used preparation',async()=>{
 bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='calendar_state'?on:name==='calendar_event'?event:{...prep,revision:4,title:'이전 제목'}));render(<CalendarMeetings {...props}/>);await screen.findByText(event.title);fireEvent.click(screen.getByRole('button',{name:event.title+' 자막에 연결'}));await waitFor(()=>expect(props.onPrepare).toHaveBeenCalledWith(expect.objectContaining({revision:4}),expect.stringContaining('캘린더 일정이 변경')));expect(props.onApply).not.toHaveBeenCalled();expect(bridge.invoke.mock.calls.filter(([name])=>name==='calendar_event')).toHaveLength(1);
});
it('keeps a failed or cancelled event from creating a preparation and opens a supported link explicitly',async()=>{
 bridge.invoke.mockImplementation((name,args)=>name==='calendar_event'?Promise.reject('일정이 변경되었습니다'):Promise.resolve(name==='calendar_state'?on:on));render(<CalendarMeetings {...props}/>);await screen.findByText(event.title);fireEvent.click(screen.getByRole('button',{name:event.title+' 준비 열기'}));await screen.findByRole('alert');expect(bridge.invoke.mock.calls.some(([name])=>name==='library_request')).toBe(false);
 fireEvent.click(screen.getByRole('button',{name:event.title+' 회의 링크 열기'}));expect(bridge.invoke).toHaveBeenCalledWith('calendar_open',{key:event.key});
});
it('ignores an old initial state after a newer native state event',async()=>{
 let finish!:(v:any)=>void;bridge.invoke.mockReturnValue(new Promise(r=>{finish=r;}));render(<CalendarMeetings {...props}/>);await waitFor(()=>expect(bridge.handlers.has('calendar-state')).toBe(true));act(()=>bridge.handlers.get('calendar-state')!({payload:on}));await screen.findByText(event.title);await act(async()=>finish(off));expect(screen.getByText(event.title)).toBeTruthy();
});
it('suppresses reminders during a meeting and snoozes the exact occurrence without starting capture',async()=>{
 bridge.invoke.mockResolvedValue(on);const view=render(<CalendarReminder active={true} onOpen={()=>{}}/>);await act(async()=>{});expect(screen.queryByRole('complementary')).toBeNull();view.rerender(<CalendarReminder active={false} onOpen={()=>{}}/>);await screen.findByRole('complementary');fireEvent.click(screen.getByRole('button',{name:'일정 알림 15분 쉬기'}));expect(bridge.invoke).toHaveBeenCalledWith('calendar_dismiss',{key:event.key,snooze:true});expect(bridge.invoke.mock.calls.some(([name])=>name==='start_meeting')).toBe(false);
});
it('toast honours text enlargement and opens the calendar instead of joining a call',async()=>{
 localStorage.setItem('yeoul-text-scale','200');bridge.invoke.mockResolvedValue(on);render(<CalendarReminderToast/>);await screen.findByRole('heading',{name:event.title});expect(document.documentElement.style.fontSize).toBe('32px');fireEvent.click(screen.getByRole('button',{name:'일정 보기'}));expect(bridge.invoke).toHaveBeenCalledWith('calendar_show',undefined);expect(bridge.invoke.mock.calls.some(([name])=>name==='calendar_open')).toBe(false);
});
it('dismisses the calendar reminder toast on Escape unless IME is composing',async()=>{
 bridge.invoke.mockResolvedValue(on);render(<CalendarReminderToast/>);await screen.findByRole('heading',{name:event.title});
 fireEvent.keyDown(document,{key:'Escape',isComposing:true});
 expect(bridge.invoke).not.toHaveBeenCalledWith('calendar_dismiss',expect.anything());
 fireEvent.keyDown(document,{key:'Escape'});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('calendar_dismiss',{key:event.key,snooze:false}));
});
