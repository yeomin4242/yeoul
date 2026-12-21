import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {TranscriptRetention} from './TranscriptRetention';
const policy={version:1,revision:0,days:null,configured_at:null,active_at:null};
const state={policy,error:''};
const review={review_token:'opaque-review',days:30,policy,meeting_count:51,meetings_with_notes:2,items:[{id:'old',title:'이전 회의',ended_at:100,has_notes:true,trashed:false}],offset:0,next_offset:50};
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation((_,args)=>Promise.resolve(args.request.op==='retention_state'?state:args.request.op==='retention_preview'?{...review,days:args.request.days,...(args.request.offset?{offset:50,next_offset:null,items:[{...review.items[0],id:'second',title:'마지막 회의'}]}:{})}:{policy:{...policy,revision:1,days:30,configured_at:100,active_at:604900},error:''}));});
afterEach(cleanup);
async function open(){fireEvent.click(screen.getByRole('button',{name:'전사 보관 기간'}));return screen.findByRole('combobox',{name:'원문과 번역 보관 기간'});}
async function inspect(){fireEvent.change(await open(),{target:{value:'30'}});fireEvent.click(screen.getByRole('button',{name:'적용 전 검토'}));await screen.findByRole('region',{name:'전사 보관 영향 검토'});}
it('defaults to keeping everything and requires review plus explicit destructive consent',async()=>{
 const busy=vi.fn();render(<TranscriptRetention onBusy={busy}/>);expect(bridge.invoke).not.toHaveBeenCalled();await inspect();
 expect(screen.getByText(/7일 뒤부터/)).toBeTruthy();expect(screen.getByText(/정리본·직접 쓴 메모·이미지·원본 음성·기존 백업은 남습니다/)).toBeTruthy();
 const apply=screen.getByRole('button',{name:'확인하고 적용'}) as HTMLButtonElement;expect(apply.disabled).toBe(true);expect(bridge.invoke.mock.calls.some(c=>c[1].request.op==='retention_configure')).toBe(false);
 fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(apply);
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retention_configure',review_token:'opaque-review',confirmed:true}}));await screen.findByText('전사 보관 설정 저장됨');expect(document.activeElement).toBe(screen.getByRole('region',{name:'전사 보관 설정'}));expect(busy).toHaveBeenLastCalledWith(false);
});
it('keeps the reviewed period across pages and resets consent for a new page or selection',async()=>{
 render(<TranscriptRetention/>);await inspect();fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(screen.getByRole('button',{name:'다음'}));await screen.findByText('마지막 회의');expect(document.activeElement).toBe(screen.getByRole('region',{name:'전사 보관 영향 검토'}));expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retention_preview',days:30,review_token:'opaque-review',offset:50}});
 fireEvent.change(screen.getByRole('combobox'),{target:{value:'7'}});expect(screen.queryByRole('region',{name:'전사 보관 영향 검토'})).toBeNull();
});
it('does not claim rollback after a lost reply, re-reads actual policy, and permits leaving',async()=>{
 let applied=false;bridge.invoke.mockImplementation((_,args)=>args.request.op==='retention_configure'?(applied=true,Promise.reject(new Error('연결 끊김'))):Promise.resolve(args.request.op==='retention_state'?{policy:applied?{...policy,revision:1,days:30,configured_at:100,active_at:604900}:policy,error:''}:review));
 const busy=vi.fn();render(<TranscriptRetention onBusy={busy}/>);await inspect();fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(screen.getByRole('button',{name:'확인하고 적용'}));await screen.findByRole('alert');expect(screen.queryByText('전사 보관 설정 저장됨')).toBeNull();expect(busy).toHaveBeenLastCalledWith(false);
 fireEvent.click(screen.getByRole('button',{name:'설정 다시 확인'}));await waitFor(()=>expect(screen.queryByRole('alert')).toBeNull());expect((screen.getByRole('combobox') as HTMLSelectElement).value).toBe('30');fireEvent.click(screen.getByRole('button',{name:'전사 보관 설정 닫기'}));expect(screen.queryByRole('region',{name:'전사 보관 설정'})).toBeNull();expect(document.activeElement).toBe(screen.getByRole('button',{name:'전사 보관 기간'}));
});
it('closes with Escape without configuring and preserves its opener focus',async()=>{
 render(<TranscriptRetention/>);await open();fireEvent.keyDown(screen.getByRole('region',{name:'전사 보관 설정'}),{key:'Escape'});expect(document.activeElement).toBe(screen.getByRole('button',{name:'전사 보관 기간'}));expect(bridge.invoke.mock.calls.some(c=>c[1].request.op==='retention_configure')).toBe(false);
});
it('ignores a late read after unmount and releases the busy state',async()=>{
 let resolve!:(v:unknown)=>void;bridge.invoke.mockReturnValue(new Promise(r=>resolve=r));const busy=vi.fn(),view=render(<TranscriptRetention onBusy={busy}/>);fireEvent.click(screen.getByRole('button',{name:'전사 보관 기간'}));view.unmount();await act(async()=>resolve(state));expect(busy).toHaveBeenLastCalledWith(false);
});

it('returns review cancellation to the period selector without changing policy',async()=>{
 render(<TranscriptRetention/>);await inspect();fireEvent.click(screen.getByRole('button',{name:'검토 취소'}));expect(document.activeElement).toBe(screen.getByRole('combobox',{name:'원문과 번역 보관 기간'}));expect(screen.queryByRole('region',{name:'전사 보관 영향 검토'})).toBeNull();expect(bridge.invoke.mock.calls.some(c=>c[1].request.op==='retention_configure')).toBe(false);
});
