import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async()=>()=>{})}));
import {LiveQuestions} from './LiveQuestions';
import {LiveScreenEvidence} from './LiveScreenEvidence';
const source={id:'E000001',quote:'Budget is 42000 USD.',meeting_id:'saved',meeting_title:'Meeting',kind:'screen',reference:'S000001'};
const image={id:'S000001',jpeg_base64:'ZmFrZQ==',ocr_text:'Slide: Budget is 42000 USD.',app_name:'Test app',window_title:'Shared slide',elapsed_ms:1200};
const props={meetingId:'saved',sessionId:'session',available:true,captionKeys:[],onReference:vi.fn()};
const answer=(id:string)=>({request_id:id,id:'answer',status:'done',question:'What is the budget?',language:'en',created_at:1,found:true,items:[{text:'Screen text: the budget is 42000 USD.',sources:[source]}],snapshot:{captured_at:1,caption_count:0,history_complete:true,notices:[],include_screens:true,screen_count:1,screen_scope:'all_saved'}});
function open(){const details=screen.getByText('회의 중 질문',{exact:true}).closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));}
function ask(){fireEvent.change(screen.getByRole('textbox',{name:'회의 중 질문 내용'}),{target:{value:'What is the budget?'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation((name,args)=>Promise.resolve(name==='ask_live'?answer(args.request.request_id):image));});afterEach(cleanup);

it('opts into saved screens explicitly and opens the exact image only after its citation is requested',async()=>{
 render(<LiveQuestions {...props}/>);open();const option=screen.getByRole('checkbox',{name:'저장 화면 포함'}) as HTMLInputElement;expect(option.checked).toBe(false);expect(bridge.invoke).not.toHaveBeenCalled();
 fireEvent.click(option);ask();await screen.findByText('Screen text: the budget is 42000 USD.');expect(bridge.invoke.mock.calls[0][1].request.include_screens).toBe(true);
 expect(screen.getByText(/화면 1장/)).toBeTruthy();fireEvent.click(screen.getByText('원문 근거 1개'));const opener=screen.getByRole('button',{name:'화면 S000001 보기'});fireEvent.click(opener);
 await screen.findByRole('img',{name:'저장된 공유 화면 S000001'});expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'get_snapshot',meeting_id:'saved',snapshot_id:'S000001'}});
 fireEvent.keyDown(screen.getByRole('dialog'),{key:'Escape'});expect(screen.queryByRole('dialog')).toBeNull();expect(document.activeElement).toBe(opener);
});
it('cancels and rejects a late screen answer when the screen option changes',async()=>{
 let finish!:(v:any)=>void;bridge.invoke.mockImplementation(name=>name==='ask_live'?new Promise(resolve=>{finish=resolve;}):Promise.resolve());render(<LiveQuestions {...props}/>);open();const option=screen.getByRole('checkbox',{name:'저장 화면 포함'});fireEvent.click(option);ask();const request=bridge.invoke.mock.calls[0][1].request;
 fireEvent.click(option);expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:request.request_id});await act(async()=>finish(answer(request.request_id)));expect(screen.queryByText('Screen text: the budget is 42000 USD.')).toBeNull();expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('What is the budget?');
});
it('offers no screen option in an unsaved meeting and submits no screen evidence',async()=>{
 render(<LiveQuestions {...props} meetingId={null}/>);open();expect(screen.queryByRole('checkbox',{name:'저장 화면 포함'})).toBeNull();ask();await waitFor(()=>expect(bridge.invoke).toHaveBeenCalled());expect(bridge.invoke.mock.calls[0][1].request.include_screens).toBe(false);
});
it('rejects an older server that ignored the requested screen scope instead of presenting a misleading answer',async()=>{
 bridge.invoke.mockImplementation((_,args)=>Promise.resolve({...answer(args.request.request_id),snapshot:{captured_at:1,caption_count:1,history_complete:true,notices:[]}}));render(<LiveQuestions {...props}/>);open();fireEvent.click(screen.getByRole('checkbox',{name:'저장 화면 포함'}));ask();await screen.findByRole('alert');expect(screen.queryByRole('article')).toBeNull();expect(screen.getByRole('alert').textContent).toContain('서버가 화면 포함 범위를 확인하지 않았습니다');
});
it('shows missing or changed evidence as an error and retries without returning the wrong image',async()=>{
 bridge.invoke.mockResolvedValueOnce({...image,id:'S000002'}).mockResolvedValueOnce({...image,ocr_text:'Different text.'}).mockResolvedValueOnce(image);render(<LiveScreenEvidence source={source} onClose={vi.fn()}/>);
 await screen.findByRole('alert');expect(screen.queryByRole('img')).toBeNull();fireEvent.click(screen.getByRole('button',{name:'다시 불러오기'}));await screen.findByRole('alert');expect(screen.queryByRole('img')).toBeNull();fireEvent.click(screen.getByRole('button',{name:'다시 불러오기'}));await screen.findByRole('img');
 const close=screen.getByRole('button',{name:'화면 근거 닫기'}),ocr=screen.getByText('화면에서 읽은 글자');close.focus();fireEvent.keyDown(close,{key:'Tab',shiftKey:true});expect(document.activeElement).toBe(ocr);fireEvent.keyDown(ocr,{key:'Tab'});expect(document.activeElement).toBe(close);
});
it('ignores a pending image after closing the reference',async()=>{
 let finish!:(v:any)=>void;bridge.invoke.mockReturnValue(new Promise(resolve=>{finish=resolve;}));const view=render(<LiveScreenEvidence source={source} onClose={vi.fn()}/>);expect(screen.getByRole('status').textContent).toContain('불러오는 중');view.unmount();await act(async()=>finish(image));expect(screen.queryByRole('dialog')).toBeNull();
});

it('sends a selected screen interval, accepts reordered acknowledgement keys and cancels when times change',async()=>{
 let finish!:(v:any)=>void;bridge.invoke.mockImplementation(name=>name==='ask_live'?new Promise(resolve=>{finish=resolve;}):Promise.resolve());
 render(<LiveQuestions {...props}/>);open();fireEvent.click(screen.getByRole('checkbox',{name:'저장 화면 포함'}));
 fireEvent.change(screen.getByLabelText('질문에 참고할 화면 범위'),{target:{value:'elapsed'}});
 fireEvent.change(screen.getByLabelText('화면 구간 시작'),{target:{value:'1:00'}});fireEvent.change(screen.getByLabelText('화면 구간 끝'),{target:{value:'2:00'}});ask();
 const request=bridge.invoke.mock.calls[0][1].request;expect(request.screen_scope).toEqual({kind:'elapsed',start_ms:60000,end_ms:120000});
 await act(async()=>finish({...answer(request.request_id),snapshot:{...answer(request.request_id).snapshot,screen_scope:{end_ms:120000,start_ms:60000,kind:'elapsed'}}}));
 await screen.findByText('Screen text: the budget is 42000 USD.');
 ask();const next=bridge.invoke.mock.calls.filter(([name])=>name==='ask_live').at(-1)![1].request;
 fireEvent.change(screen.getByLabelText('화면 구간 끝'),{target:{value:'3:00'}});
 expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:next.request_id});
});
it('rejects invalid intervals and servers that broaden a requested interval',async()=>{
 render(<LiveQuestions {...props}/>);open();fireEvent.click(screen.getByRole('checkbox',{name:'저장 화면 포함'}));fireEvent.change(screen.getByLabelText('질문에 참고할 화면 범위'),{target:{value:'elapsed'}});
 fireEvent.change(screen.getByLabelText('화면 구간 시작'),{target:{value:'1:90'}});ask();expect(bridge.invoke).not.toHaveBeenCalled();expect(screen.getByRole('alert').textContent).toContain('분:초');
 fireEvent.change(screen.getByLabelText('화면 구간 시작'),{target:{value:'1:00'}});ask();await screen.findByRole('alert');expect(screen.queryByRole('article')).toBeNull();
 expect(screen.getByRole('alert').textContent).toContain('서버가 화면 포함 범위를 확인하지 않았습니다');
});

it('sends a selected screen interval, accepts reordered acknowledgement keys and cancels when times change',async()=>{
 let finish!:(v:any)=>void;bridge.invoke.mockImplementation(name=>name==='ask_live'?new Promise(resolve=>{finish=resolve;}):Promise.resolve());
 render(<LiveQuestions {...props}/>);open();fireEvent.click(screen.getByRole('checkbox',{name:'저장 화면 포함'}));
 fireEvent.change(screen.getByLabelText('질문에 참고할 화면 범위'),{target:{value:'elapsed'}});
 fireEvent.change(screen.getByLabelText('화면 구간 시작'),{target:{value:'1:00'}});fireEvent.change(screen.getByLabelText('화면 구간 끝'),{target:{value:'2:00'}});ask();
 const request=bridge.invoke.mock.calls[0][1].request;expect(request.screen_scope).toEqual({kind:'elapsed',start_ms:60000,end_ms:120000});
 await act(async()=>finish({...answer(request.request_id),snapshot:{...answer(request.request_id).snapshot,screen_scope:{end_ms:120000,start_ms:60000,kind:'elapsed'}}}));
 await screen.findByText('Screen text: the budget is 42000 USD.');
 ask();const next=bridge.invoke.mock.calls.filter(([name])=>name==='ask_live').at(-1)![1].request;
 fireEvent.change(screen.getByLabelText('화면 구간 끝'),{target:{value:'3:00'}});
 expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:next.request_id});
});
it('rejects invalid intervals and servers that broaden a requested interval',async()=>{
 render(<LiveQuestions {...props}/>);open();fireEvent.click(screen.getByRole('checkbox',{name:'저장 화면 포함'}));fireEvent.change(screen.getByLabelText('질문에 참고할 화면 범위'),{target:{value:'elapsed'}});
 fireEvent.change(screen.getByLabelText('화면 구간 시작'),{target:{value:'1:90'}});ask();expect(bridge.invoke).not.toHaveBeenCalled();expect(screen.getByRole('alert').textContent).toContain('분:초');
 fireEvent.change(screen.getByLabelText('화면 구간 시작'),{target:{value:'1:00'}});ask();await screen.findByRole('alert');expect(screen.queryByRole('article')).toBeNull();
 expect(screen.getByRole('alert').textContent).toContain('서버가 화면 포함 범위를 확인하지 않았습니다');
});
