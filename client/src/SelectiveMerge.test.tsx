import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {SelectiveMerge} from './SelectiveMerge';
const rows=[{id:'A',title:'첫 회의',started_at:1,folder:'연구',trashed_at:null,current:null},{id:'a',title:'중복 회의',started_at:2,folder:'연구',trashed_at:null,current:{title:'현재 회의',started_at:2,trashed_at:null}}];
const catalog={items:rows,total:2,next_offset:null,folders:['','연구']};
const summary={meetings:1,new:1,copies:0,replacements:0,captions:2,screens:1,versions:1,questions:0,excluded_questions:0,preparation_snapshots:0,affected_current_questions:0,affected_current_preparations:0};
const props=()=>({token:'review-token',disabled:false,onBusy:vi.fn(),onCommit:vi.fn()});
function deferred(){let resolve!:(v:any)=>void;return{promise:new Promise(done=>resolve=done),resolve};}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation(async(_,args)=>args.action==='merge_list'?catalog:args.action==='merge_preview'?{review_token:'plan-token',selection:args.selection,summary:{...summary,meetings:args.selection.length,new:args.selection.filter((i:any)=>i.action==='import').length,copies:args.selection.filter((i:any)=>i.action==='copy').length,replacements:args.selection.filter((i:any)=>i.action==='replace').length}}:undefined);});afterEach(cleanup);
it('skips duplicates by default and commits only the exact reviewed selection after explicit confirmation',async()=>{
 const p=props();render(<SelectiveMerge {...p}/>);await screen.findByRole('checkbox',{name:'첫 회의 가져오기'});
 expect((screen.getByRole('checkbox',{name:'중복 회의 가져오기'}) as HTMLInputElement).checked).toBe(false);
 fireEvent.click(screen.getByRole('checkbox',{name:'첫 회의 가져오기'}));fireEvent.click(screen.getByRole('button',{name:'선택 확인'}));await screen.findByRole('region',{name:'선택 병합 영향 확인'});
 expect((screen.getByRole('button',{name:'가져오기'}) as HTMLButtonElement).disabled).toBe(true);
 expect(bridge.invoke).toHaveBeenCalledWith('archive_backup',expect.objectContaining({action:'merge_preview',selection:[{id:'A',action:'import'}]}));expect(p.onCommit).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('checkbox',{name:'선택 병합 내용 확인'}));fireEvent.click(screen.getByRole('button',{name:'가져오기'}));expect(p.onCommit).toHaveBeenCalledWith('plan-token',expect.any(HTMLElement));
});
it('invalidates consent when a duplicate choice changes and keeps ASCII identity order',async()=>{
 const p=props();render(<SelectiveMerge {...p}/>);await screen.findByRole('checkbox',{name:'첫 회의 가져오기'});fireEvent.click(screen.getByRole('checkbox',{name:'첫 회의 가져오기'}));fireEvent.change(screen.getByRole('combobox',{name:'중복 회의 중복 처리'}),{target:{value:'copy'}});
 fireEvent.click(screen.getByRole('button',{name:'선택 확인'}));await screen.findByRole('checkbox',{name:'선택 병합 내용 확인'});fireEvent.click(screen.getByRole('checkbox',{name:'선택 병합 내용 확인'}));
 fireEvent.change(screen.getByRole('combobox',{name:'중복 회의 중복 처리'}),{target:{value:'replace'}});expect(screen.queryByRole('region',{name:'선택 병합 영향 확인'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'선택 확인'}));await screen.findByRole('region',{name:'선택 병합 영향 확인'});const call=bridge.invoke.mock.calls.filter(([,args])=>args.action==='merge_preview').at(-1)![1];expect(call.selection).toEqual([{id:'A',action:'import'},{id:'a',action:'replace'}]);
 expect((screen.getByRole('checkbox',{name:'선택 병합 내용 확인'}) as HTMLInputElement).checked).toBe(false);
});
it('selects every new record in the filtered folder beyond the first page while skipping existing IDs',async()=>{
 bridge.invoke.mockImplementation(async(_,args)=>args.action==='merge_list'?args.pageSize===1000?{...catalog,items:[...rows,{...rows[0],id:'z',title:'다음 페이지'}],total:3}:{...catalog,total:3,next_offset:50}:undefined);
 render(<SelectiveMerge {...props()}/>);await screen.findByRole('button',{name:'이 범위의 새 회의 선택'});fireEvent.change(screen.getByRole('combobox',{name:'백업 폴더'}),{target:{value:'folder:연구'}});await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('archive_backup',expect.objectContaining({filters:expect.objectContaining({folder:'연구'})})));
 await waitFor(()=>expect((screen.getByRole('button',{name:'이 범위의 새 회의 선택'}) as HTMLButtonElement).disabled).toBe(false));fireEvent.click(screen.getByRole('button',{name:'이 범위의 새 회의 선택'}));await screen.findByText('2개 선택');expect(bridge.invoke).toHaveBeenCalledWith('archive_backup',expect.objectContaining({pageSize:1000,filters:expect.objectContaining({folder:'연구'})}));expect((screen.getByRole('checkbox',{name:'중복 회의 가져오기'}) as HTMLInputElement).checked).toBe(false);
});
it('rejects an acknowledgement for a different selection and never calls commit',async()=>{
 bridge.invoke.mockImplementation(async(_,args)=>args.action==='merge_list'?catalog:{review_token:'wrong',selection:[{id:'other',action:'import'}],summary});const p=props();render(<SelectiveMerge {...p}/>);await screen.findByRole('checkbox',{name:'첫 회의 가져오기'});fireEvent.click(screen.getByRole('checkbox',{name:'첫 회의 가져오기'}));fireEvent.click(screen.getByRole('button',{name:'선택 확인'}));await screen.findByRole('alert');expect(screen.queryByRole('button',{name:'가져오기'})).toBeNull();expect(p.onCommit).not.toHaveBeenCalled();
});
it('does not accept late preview after selection changes and cancels only its own request on unmount',async()=>{
 const pending=deferred();bridge.invoke.mockImplementation((_,args)=>args.action==='merge_list'?Promise.resolve(catalog):pending.promise);const p=props(),view=render(<SelectiveMerge {...p}/>);await screen.findByRole('checkbox',{name:'첫 회의 가져오기'});fireEvent.click(screen.getByRole('checkbox',{name:'첫 회의 가져오기'}));fireEvent.click(screen.getByRole('button',{name:'선택 확인'}));const args=bridge.invoke.mock.calls.find(([,a])=>a.action==='merge_preview')![1];view.unmount();expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes',{requestId:args.requestId});await act(async()=>pending.resolve({review_token:'late',selection:args.selection,summary}));expect(p.onCommit).not.toHaveBeenCalled();expect(p.onBusy).toHaveBeenLastCalledWith(false);
});

it('requires applying a draft search before selecting all and keeps the prior selection visible',async()=>{
 render(<SelectiveMerge {...props()}/>);await screen.findByRole('checkbox',{name:'첫 회의 가져오기'});fireEvent.click(screen.getByRole('checkbox',{name:'첫 회의 가져오기'}));fireEvent.change(screen.getByRole('searchbox',{name:'백업 회의 검색'}),{target:{value:'다른 조건'}});
 expect((screen.getByRole('button',{name:'이 범위의 새 회의 선택'}) as HTMLButtonElement).disabled).toBe(true);expect(screen.getByText('1개 선택')).toBeTruthy();expect(bridge.invoke.mock.calls.some(([,args])=>args.pageSize===1000)).toBe(false);
 fireEvent.click(screen.getByRole('button',{name:'백업 검색 적용'}));await waitFor(()=>expect((screen.getByRole('button',{name:'이 범위의 새 회의 선택'}) as HTMLButtonElement).disabled).toBe(false));
});
