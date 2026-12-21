import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {TranscriptDeletion} from './TranscriptDeletion';
import type {MeetingDetail} from './MeetingLibrary';
const meeting={id:'saved',title:'Meeting',status:'completed',ended_at:100,caption_count:2,captions:[{id:'C000001',key:'saved:u1',source:'mic',language:'ko',target_language:'en',text:'비공개 내용',translation:'PRIVATE',status:'ok',start_sample:0,end_sample:16000},{id:'C000002',key:'saved:u2',source:'system',language:'en',target_language:'ko',text:'KEEP SOURCE',translation:'남길 번역',status:'ok',start_sample:16000,end_sample:32000}]} as MeetingDetail;
const review={meeting_id:'saved',version:'v1',review_token:'opaque',caption_count:1,remaining_count:1,items:[meeting.captions[0]]};
const after={...meeting,caption_count:1,captions:[meeting.captions[1]],transcript_storage:{deleted_at:100,erased_through_ordinal:-1,revision:1}};
const updated=vi.fn(),busy=vi.fn();
const deferred=()=>{let resolve!:(v:unknown)=>void;return {promise:new Promise(r=>resolve=r),resolve};};
function Editor({detail=meeting,disabled=false}:{detail?:MeetingDetail;disabled?:boolean}){return <TranscriptDeletion meeting={detail} disabled={disabled} onBusy={busy} onDeleted={updated}>{selection=><>{detail.captions.map(c=><div key={c.id}>{selection&&<input type="checkbox" aria-label={c.id+' 삭제 선택'} checked={selection.ids.has(c.id)} onChange={()=>selection.toggle(c.id)}/>}<p>{c.text}</p></div>)}</>}</TranscriptDeletion>;}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation((_,args)=>Promise.resolve(args.request.op==='transcript_delete_preview'?review:{deleted_count:1,meeting:after}));updated.mockReset();busy.mockReset();});afterEach(cleanup);
async function select(){fireEvent.click(screen.getByRole('button',{name:'전사 일부 삭제'}));fireEvent.click(screen.getByRole('checkbox',{name:'C000001 삭제 선택'}));fireEvent.click(screen.getByRole('button',{name:'삭제 검토'}));await screen.findByRole('region',{name:'선택 전사 삭제 검토'});}
it('requires explicit selection, exact reviewed sentences and irreversible consent before deleting',async()=>{
 render(<Editor/>);expect(bridge.invoke).not.toHaveBeenCalled();await select();
 expect(bridge.invoke.mock.calls).toEqual([['library_request',{request:{op:'transcript_delete_preview',meeting_id:'saved',caption_ids:['C000001']}}]]);
 expect(screen.getByRole('heading',{name:'1개 발화 삭제'})).toBe(document.activeElement);expect(screen.getByRole('region',{name:'선택 전사 삭제 검토'}).textContent).toContain('비공개 내용');expect(screen.getByRole('region',{name:'선택 전사 삭제 검토'}).textContent).toContain('질문 이력 전체');
 const confirm=screen.getByRole('button',{name:'선택 전사 삭제'}) as HTMLButtonElement;expect(confirm.disabled).toBe(true);fireEvent.click(confirm);expect(bridge.invoke).toHaveBeenCalledTimes(1);
 fireEvent.click(screen.getByRole('checkbox',{name:'되돌릴 수 없음을 확인했습니다.'}));fireEvent.click(confirm);await waitFor(()=>expect(updated).toHaveBeenCalledWith(after));expect(bridge.invoke.mock.calls[1]).toEqual(['library_request',{request:{op:'transcript_delete_confirm',review_token:'opaque',confirmed:true}}]);
});
it('returns to selection on Escape without touching stored text and restores focus',async()=>{
 render(<Editor/>);await select();fireEvent.keyDown(screen.getByRole('heading'),{key:'Escape'});await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole('button',{name:'삭제 검토'})));expect(screen.queryByRole('region',{name:'선택 전사 삭제 검토'})).toBeNull();expect((screen.getByRole('checkbox',{name:'C000001 삭제 선택'}) as HTMLInputElement).checked).toBe(true);fireEvent.click(screen.getByRole('button',{name:'선택 취소'}));expect(document.activeElement).toBe(screen.getByRole('button',{name:'전사 일부 삭제'}));expect(bridge.invoke).toHaveBeenCalledTimes(1);
});
it('rejects a mismatched preview and preserves selected utterances',async()=>{
 bridge.invoke.mockResolvedValue({...review,items:[meeting.captions[1]]});render(<Editor/>);fireEvent.click(screen.getByRole('button',{name:'전사 일부 삭제'}));fireEvent.click(screen.getByRole('checkbox',{name:'C000001 삭제 선택'}));fireEvent.click(screen.getByRole('button',{name:'삭제 검토'}));await screen.findByRole('alert');expect(screen.queryByRole('region',{name:'선택 전사 삭제 검토'})).toBeNull();expect(updated).not.toHaveBeenCalled();expect((screen.getByRole('checkbox',{name:'C000001 삭제 선택'}) as HTMLInputElement).checked).toBe(true);
});
it('keeps a reviewed receipt for retry when the confirmation reply is lost',async()=>{
 render(<Editor/>);await select();bridge.invoke.mockRejectedValueOnce('connection lost');fireEvent.click(screen.getByRole('checkbox',{name:'되돌릴 수 없음을 확인했습니다.'}));fireEvent.click(screen.getByRole('button',{name:'선택 전사 삭제'}));await screen.findByRole('alert');expect(updated).not.toHaveBeenCalled();expect(screen.getByRole('alert').textContent).toContain('삭제 여부가 불확실');fireEvent.click(screen.getByRole('button',{name:'선택 전사 삭제'}));await waitFor(()=>expect(updated).toHaveBeenCalledWith(after));expect(bridge.invoke.mock.calls.slice(1).map(c=>c[1].request.review_token)).toEqual(['opaque','opaque']);
});
it('drops a late preview after the underlying source revision changes',async()=>{
 const pending=deferred();bridge.invoke.mockReturnValue(pending.promise);const view=render(<Editor/>);fireEvent.click(screen.getByRole('button',{name:'전사 일부 삭제'}));fireEvent.click(screen.getByRole('checkbox',{name:'C000001 삭제 선택'}));fireEvent.click(screen.getByRole('button',{name:'삭제 검토'}));view.rerender(<Editor detail={after}/>);await act(async()=>pending.resolve(review));expect(screen.queryByRole('region',{name:'선택 전사 삭제 검토'})).toBeNull();expect(updated).not.toHaveBeenCalled();expect((screen.getByRole('button',{name:'전사 일부 삭제'}) as HTMLButtonElement).disabled).toBe(false);
});
it('supports selecting and clearing all visible captions in one click',()=>{
 render(<Editor/>);
 fireEvent.click(screen.getByRole('button',{name:'전사 일부 삭제'}));
 fireEvent.click(screen.getByRole('button',{name:'전체 선택'}));
 expect(screen.getByRole('status',{name:'2개 선택'})).toBeTruthy();
 expect((screen.getByRole('checkbox',{name:'C000001 삭제 선택'}) as HTMLInputElement).checked).toBe(true);
 expect((screen.getByRole('checkbox',{name:'C000002 삭제 선택'}) as HTMLInputElement).checked).toBe(true);
 fireEvent.click(screen.getByRole('button',{name:'선택 해제'}));
 expect(screen.getByRole('status',{name:'0개 선택'})).toBeTruthy();
});
