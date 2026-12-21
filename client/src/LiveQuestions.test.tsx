import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),progress:null as null|((event:any)=>void)}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async(_,fn)=>{bridge.progress=fn;return()=>{};})}));
import {LiveQuestions,type LiveAnswer} from './LiveQuestions';
function deferred(){let resolve!:(value:any)=>void;let reject!:(value:any)=>void;return {promise:new Promise((a,b)=>{resolve=a;reject=b;}),resolve,reject};}
const props={sessionId:'live',available:true,captionKeys:['live:one'],onReference:vi.fn()};
const answer=(request_id:string):LiveAnswer=>({request_id,id:'answer',created_at:1792125737,status:'done',question:'What was agreed?',language:'en',found:true,items:[{text:'We agreed to review the proposal.',sources:[{id:'E000001',quote:'We agreed to review the proposal.',meeting_id:'meeting',meeting_title:'현재 회의',kind:'transcript',reference:'live:one',language:'en'}]}],snapshot:{captured_at:1792125737,caption_count:1,history_complete:true,notices:[]},source_characters:32});
function open(){const d=screen.getByText('회의 중 질문',{exact:true}).closest('details')!;d.open=true;fireEvent(d,new Event('toggle'));}
function ask(){fireEvent.change(screen.getByRole('textbox',{name:'회의 중 질문 내용'}),{target:{value:'What was agreed?'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));return [...bridge.invoke.mock.calls].reverse().find(([name])=>name==='ask_live')![1].request;}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockResolvedValue(undefined);props.onReference.mockClear();});afterEach(cleanup);
describe('live meeting questions',()=>{
 it('binds progress and grounded answer to the current request, opens a caption and copies quotes',async()=>{
  const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());render(<LiveQuestions {...props}/>);open();const request=ask();expect(request.session_id).toBe('live');expect(request.entries).toBeUndefined();
  act(()=>bridge.progress!({payload:{request_id:'old',phase:'answering'}}));expect(screen.queryByText('답변 중…')).toBeNull();
  act(()=>bridge.progress!({payload:{request_id:request.request_id,phase:'answering'}}));expect(screen.getByText('답변 중…')).toBeTruthy();
  await act(async()=>pending.resolve(answer(request.request_id)));expect(screen.getAllByText('We agreed to review the proposal.').length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole('button',{name:'새 답변 보기'}));expect(document.activeElement).toBe(screen.getByRole('article'));
  fireEvent.click(screen.getByText('원문 근거 1개'));fireEvent.click(screen.getByRole('button',{name:'해당 자막으로 이동'}));expect(props.onReference).toHaveBeenCalledWith('live:one');
  fireEvent.click(screen.getByRole('button',{name:'답변·근거 복사'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:expect.stringContaining('[live:one] We agreed to review the proposal.')}));
  expect(bridge.invoke.mock.calls.some(([name])=>name==='library_request'||name==='save_settings')).toBe(false);
 });
 it('editing cancels generation and ignores a late answer without erasing the new question',async()=>{
  const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());render(<LiveQuestions {...props}/>);open();const request=ask();
  fireEvent.change(screen.getByRole('textbox',{name:'회의 중 질문 내용'}),{target:{value:'A different question'}});expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:request.request_id});
  await act(async()=>pending.resolve(answer(request.request_id)));expect(screen.queryByText('We agreed to review the proposal.')).toBeNull();expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('A different question');
 });
 it('reconnect cancels pending work but keeps an earlier answer and the current question',async()=>{
  let pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());const view=render(<LiveQuestions {...props}/>);open();let request=ask();await act(async()=>pending.resolve(answer(request.request_id)));
  pending=deferred();request=ask();view.rerender(<LiveQuestions {...props} available={false} sessionId="next"/>);expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:request.request_id});
  await act(async()=>pending.resolve({...answer(request.request_id),id:'stale'}));expect(screen.getAllByRole('article').length).toBe(1);expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('What was agreed?');expect((screen.getByRole('button',{name:'질문하기'}) as HTMLButtonElement).disabled).toBe(true);
 });
 it('Escape cancels only the live question and restores summary focus',async()=>{
  const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());render(<LiveQuestions {...props}/>);open();const request=ask();fireEvent.keyDown(screen.getByRole('textbox',{name:'회의 중 질문 내용'}),{key:'Escape'});expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:request.request_id});expect(document.activeElement).toBe(screen.getByText('회의 중 질문',{exact:true}));expect(bridge.invoke.mock.calls.some(([name])=>name==='cancel_composer'||name==='cancel_notes')).toBe(false);
 });
 it('shows incomplete source scope and absent caption references without inventing a jump',async()=>{
  const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());render(<LiveQuestions {...props} captionKeys={[]}/>);open();const request=ask();const value=answer(request.request_id);value.snapshot.history_complete=false;value.snapshot.notices=['음성 누락 구간이 있습니다.'];await act(async()=>pending.resolve(value));
  expect(screen.getByText('서버가 이전 연결의 원문을 보유하지 않아 현재 연결 이후 범위만 검토했습니다.')).toBeTruthy();expect(screen.getByText('음성 누락 구간이 있습니다.')).toBeTruthy();fireEvent.click(screen.getByText('원문 근거 1개'));expect((screen.getByRole('button',{name:'해당 자막으로 이동'}) as HTMLButtonElement).disabled).toBe(true);
 });
 it('keeps input on busy, errors and a mismatched response',async()=>{
  for(const result of [{request_id:'wrong',status:'done'},'busy',new Error('server unavailable')]){
   bridge.invoke.mockReset();const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());const view=render(<LiveQuestions {...props}/>);open();const request=ask();await act(async()=>result instanceof Error?pending.reject(result):pending.resolve(result==='busy'?{request_id:request.request_id,status:'busy'}:result));
   expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('What was agreed?');expect(screen.queryAllByRole('article').length).toBe(0);view.unmount();
  }
 });
});

it('changing source scope cancels a broader request and keeps the input without accepting its late answer',async()=>{
 const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());render(<LiveQuestions {...props}/>);open();const old=ask();
 fireEvent.change(screen.getByRole('combobox',{name:'회의 중 질문 범위'}),{target:{value:'10'}});
 expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:old.request_id});expect((screen.getByRole('checkbox',{name:'내 메모 포함'}) as HTMLInputElement).checked).toBe(false);
 await act(async()=>pending.resolve(answer(old.request_id)));expect(screen.queryByRole('article')).toBeNull();expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('What was agreed?');
 const next=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?next.promise:Promise.resolve());fireEvent.click(screen.getByRole('button',{name:'질문하기'}));const latest=bridge.invoke.mock.calls.filter(([name])=>name==='ask_live').at(-1)![1].request;
 expect(latest.evidence_scope).toEqual({kind:'recent',count:10});expect(latest.include_notes).toBe(false);
 const result=answer(latest.request_id);result.snapshot={...result.snapshot,evidence_scope:{kind:'recent',count:10},caption_count:3,includes_personal_notes:false};await act(async()=>next.resolve(result));expect(screen.getByRole('article').textContent).toContain('최근 10개 발화 · 3개');
 fireEvent.click(screen.getByRole('button',{name:'답변·근거 복사'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:expect.stringContaining('최근 10개 발화 · 확정 발화 3개')}));
});
it('changing the selected caption anchor or note inclusion invalidates pending work while preserving the draft',async()=>{
 const pending=deferred();bridge.invoke.mockImplementation(name=>name==='ask_live'?pending.promise:Promise.resolve());const view=render(<LiveQuestions {...props} startAt={{key:'live:one',label:'00:01 · 화자 1',sequence:1}}/>);open();const old=ask();expect(old.evidence_scope).toEqual({kind:'from_caption',caption_key:'live:one'});expect(old.include_notes).toBe(false);
 view.rerender(<LiveQuestions {...props} startAt={{key:'live:two',label:'00:02 · 화자 2',sequence:2}}/>);expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:old.request_id});await act(async()=>pending.resolve(answer(old.request_id)));expect(screen.queryByRole('article')).toBeNull();
 expect((screen.getByRole('combobox',{name:'회의 중 질문 범위'}) as HTMLSelectElement).value).toBe('from');expect(screen.getByRole('option',{name:'00:02 · 화자 2부터'})).toBeTruthy();
 bridge.invoke.mockImplementation(name=>name==='ask_live'?new Promise(()=>{}):Promise.resolve());fireEvent.click(screen.getByRole('button',{name:'질문하기'}));const latest=bridge.invoke.mock.calls.filter(([name])=>name==='ask_live').at(-1)![1].request;expect(latest.evidence_scope).toEqual({kind:'from_caption',caption_key:'live:two'});
 fireEvent.click(screen.getByRole('checkbox',{name:'내 메모 포함'}));expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:latest.request_id});expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('What was agreed?');
});

it('clears derived answers on source change but preserves the typed next question',async()=>{
 bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='ask_live'?answer(args.request.request_id):undefined));const view=render(<LiveQuestions {...props}/>);open();ask();await waitFor(()=>expect(screen.queryAllByRole('article').length).toBe(1));
 const input=screen.getByRole('textbox',{name:'회의 중 질문 내용'});fireEvent.change(input,{target:{value:'KEEP NEXT QUESTION'}});
 view.rerender(<LiveQuestions {...props} evidenceEpoch={1}/>);
 expect(screen.queryByRole('article')).toBeNull();expect((input as HTMLTextAreaElement).value).toBe('KEEP NEXT QUESTION');
});
it('marks copied answer visually and ignores Escape while IME is composing',async()=>{
 const onClose=vi.fn();
 bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='ask_live'?answer(args.request.request_id):undefined));
 render(<LiveQuestions {...props} panel={{open:true,onClose}}/>);
 const input=screen.getByRole('textbox',{name:'회의 중 질문 내용'});
 fireEvent.keyDown(input,{key:'Escape',isComposing:true});
 expect(onClose).not.toHaveBeenCalled();
 ask();await waitFor(()=>expect(screen.queryAllByRole('article').length).toBe(1));
 const copyButton=screen.getByRole('button',{name:'답변·근거 복사'});
 fireEvent.click(copyButton);
 await waitFor(()=>expect(screen.getByRole('button',{name:'답변·근거 복사됨'}).getAttribute('data-copied')).toBe('true'));
});
