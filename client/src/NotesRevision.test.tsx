import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {NotesRevision} from './NotesRevision';
import type {MeetingDetail} from './MeetingLibrary';
const meeting={id:'m',title:'회의',notes:'기존 정리',notes_revision:4,metadata_revision:1,started_at:1,ended_at:2,status:'completed',languages:['ko','en'],caption_count:1,captions:[{id:'C000001',source:'mic',language:'ko',target_language:'en',text:'금요일까지 정리하겠습니다.',translation:'I will do it by Friday.',status:'ok',start_sample:0,end_sample:16000}],notices:[]} as MeetingDetail;
const proposal={proposal_id:'private-token',meeting_id:'m',expected_revision:4,notes:'# 회의\n## 할 일\n- 금요일까지 정리한다. [C000001]',language:'ko',expires_in_s:900};
function deferred(){let resolve!:(value:any)=>void,reject!:(value:any)=>void;return {promise:new Promise((a,b)=>{resolve=a;reject=b;}),resolve,reject};}
const props={meeting,language:'ko' as const,disabled:false,onBusy:vi.fn(),onApplied:vi.fn(),onReference:vi.fn()};
function open(){fireEvent.click(screen.getByRole('button',{name:'AI로 회의록 수정'}));}
function submit(){fireEvent.change(screen.getByRole('textbox',{name:'회의록 수정 요청'}),{target:{value:'할 일만 짧게 정리해줘'}});fireEvent.click(screen.getByRole('button',{name:'수정안 만들기'}));}
beforeEach(()=>{
 Object.defineProperty(HTMLDialogElement.prototype,'showModal',{configurable:true,value:function(){this.open=true;}});Object.defineProperty(HTMLDialogElement.prototype,'close',{configurable:true,value:function(){this.open=false;}});
 bridge.invoke.mockReset();bridge.invoke.mockImplementation((_name,args)=>Promise.resolve(args?.request?.op==='revise_notes'?proposal:args?.request?.op==='apply_notes_revision'?{...meeting,notes:proposal.notes,notes_revision:5}:{}));Object.values(props).forEach(v=>{if(vi.isMockFunction(v))v.mockClear();});
});afterEach(cleanup);
it('previews without saving and applies only the server proposal token with a base revision',async()=>{
 render(<NotesRevision {...props}/>);open();expect(document.activeElement).toBe(screen.getByRole('textbox',{name:'회의록 수정 요청'}));submit();await screen.findByRole('region',{name:'수정안 미리보기'});
 expect(props.onApplied).not.toHaveBeenCalled();expect(bridge.invoke.mock.calls.find(([,a])=>a?.request?.op==='revise_notes')?.[1].request).toMatchObject({meeting_id:'m',expected_revision:4,feedback:'할 일만 짧게 정리해줘',language:'ko',request_id:expect.any(String)});
 fireEvent.click(screen.getByRole('button',{name:'적용'}));await waitFor(()=>expect(props.onApplied).toHaveBeenCalledWith(expect.objectContaining({notes_revision:5})));
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'apply_notes_revision',meeting_id:'m',proposal_id:'private-token',expected_revision:4}});expect(screen.queryByRole('dialog')).toBeNull();
});
it('changing the request discards the previous proposal and cannot apply stale text',async()=>{
 render(<NotesRevision {...props}/>);open();submit();await screen.findByRole('button',{name:'적용'});fireEvent.change(screen.getByRole('textbox',{name:'회의록 수정 요청'}),{target:{value:'시간순으로 바꿔줘'}});
 expect(screen.queryByRole('button',{name:'적용'})).toBeNull();expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'discard_notes_revision',meeting_id:'m',proposal_id:'private-token'}});
});
it('cancels only its own request and ignores a late proposal until the transport finishes',async()=>{
 const pending=deferred();bridge.invoke.mockImplementation((_n,a)=>a?.request?.op==='revise_notes'?pending.promise:Promise.resolve({}));render(<NotesRevision {...props}/>);open();submit();const id=bridge.invoke.mock.calls.find(([,a])=>a?.request?.op==='revise_notes')![1].request.request_id;
 fireEvent.click(screen.getByRole('button',{name:'수정 생성 취소'}));expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes',{requestId:id});expect(props.onBusy).toHaveBeenLastCalledWith(true);
 await act(async()=>pending.resolve(proposal));expect(screen.queryByRole('button',{name:'적용'})).toBeNull();expect(props.onBusy).toHaveBeenLastCalledWith(false);expect(props.onApplied).not.toHaveBeenCalled();
});
it('invalidates preview on a newer saved revision and ignores old in-flight results',async()=>{
 const pending=deferred();bridge.invoke.mockImplementation((_n,a)=>a?.request?.op==='revise_notes'?pending.promise:Promise.resolve({}));const view=render(<NotesRevision {...props}/>);open();submit();view.rerender(<NotesRevision {...props} meeting={{...meeting,notes_revision:5}}/>);await act(async()=>pending.resolve(proposal));expect(screen.queryByRole('button',{name:'적용'})).toBeNull();expect(props.onApplied).not.toHaveBeenCalled();
});
it('preserves the request and preview on an apply conflict, with an actionable error',async()=>{
 bridge.invoke.mockImplementation((_n,a)=>a?.request?.op==='apply_notes_revision'?Promise.reject('회의 기록이 바뀌었습니다. 수정안을 다시 만들어 주세요.'):Promise.resolve(a?.request?.op==='revise_notes'?proposal:{}));render(<NotesRevision {...props}/>);open();submit();fireEvent.click(await screen.findByRole('button',{name:'적용'}));await screen.findByRole('alert');expect(screen.getByRole('region',{name:'수정안 미리보기'})).toBeTruthy();expect((screen.getByRole('textbox',{name:'회의록 수정 요청'}) as HTMLTextAreaElement).value).toBe('할 일만 짧게 정리해줘');expect(props.onApplied).not.toHaveBeenCalled();
});
it('opens the original evidence without applying, and retains the preview for reopening',async()=>{
 render(<NotesRevision {...props}/>);open();submit();fireEvent.click(await screen.findByRole('button',{name:'근거 C000001'}));expect(props.onReference).toHaveBeenCalledWith('C000001');expect(props.onApplied).not.toHaveBeenCalled();expect(screen.queryByRole('dialog')).toBeNull();open();expect(screen.getByRole('region',{name:'수정안 미리보기'})).toBeTruthy();
});
it('rejects a proposal from another meeting instead of enabling apply',async()=>{
 bridge.invoke.mockResolvedValue({...proposal,meeting_id:'other'});render(<NotesRevision {...props}/>);open();submit();await screen.findByRole('alert');expect(screen.queryByRole('button',{name:'적용'})).toBeNull();
});

it('reconciles a lost apply acknowledgement by reading the committed revision without a second write',async()=>{
 bridge.invoke.mockImplementation((_n,a)=>a?.request?.op==='apply_notes_revision'?Promise.reject('응답 연결이 끊겼습니다.'):Promise.resolve(a?.request?.op==='revise_notes'?proposal:a?.request?.op==='get'?{...meeting,notes_revision:5,notes:proposal.notes}:{}));
 render(<NotesRevision {...props}/>);open();submit();fireEvent.click(await screen.findByRole('button',{name:'적용'}));await waitFor(()=>expect(props.onApplied).toHaveBeenCalledWith(expect.objectContaining({notes_revision:5})));
 expect(bridge.invoke.mock.calls.filter(([,a])=>a?.request?.op==='apply_notes_revision')).toHaveLength(1);expect(screen.queryByRole('dialog')).toBeNull();
});
it('closes the revision dialog when clicking outside its backdrop bounds',()=>{
 render(<NotesRevision {...props}/>);open();
 const dialog=screen.getByRole('dialog') as HTMLDialogElement;
 vi.spyOn(dialog,'getBoundingClientRect').mockReturnValue({left:100,top:100,right:400,bottom:300,width:300,height:200,x:100,y:100,toJSON:()=>({})});
 fireEvent.click(dialog,{clientX:200,clientY:200});
 expect(screen.getByRole('dialog')).toBe(dialog);
 fireEvent.click(dialog,{clientX:10,clientY:10});
 expect(screen.queryByRole('dialog')).toBeNull();
});
