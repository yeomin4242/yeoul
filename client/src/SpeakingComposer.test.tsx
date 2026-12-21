import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),progress:null as null|((event:any)=>void)}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async(_,handler)=>{bridge.progress=handler;return()=>{};})}));
import {SpeakingComposer} from './SpeakingComposer';
function deferred(){let resolve!:(value:any)=>void;let reject!:(reason:any)=>void;return {promise:new Promise((a,b)=>{resolve=a;reject=b;}),resolve,reject};}
function open(){const d=screen.getByText('발언 준비').closest('details')!;d.open=true;fireEvent(d,new Event('toggle'));}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockResolvedValue(undefined);localStorage.clear();});
afterEach(cleanup);
describe('speaking preparation',()=>{
 it('streams only the current request and copies a completed translation without writing meeting records',async()=>{
  const pending=deferred();bridge.invoke.mockImplementation(command=>command==='compose_translation'?pending.promise:Promise.resolve());render(<SpeakingComposer languages={['ko','en']} disabled={false} sessionId="session"/>);open();
  fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'내일 확인하겠습니다.'}});fireEvent.keyDown(screen.getByRole('textbox',{name:'발언 준비 원문'}),{key:'Enter',ctrlKey:true});
  const input=bridge.invoke.mock.calls.find(([command])=>command==='compose_translation')![1].request;
  expect(input.session_id).toBe('session');expect(input.source).toBe('ko');expect(input.target).toBe('en');expect(input.token).toBeUndefined();
  act(()=>bridge.progress!({payload:{request_id:'old',phase:'translating',text:'STALE'}}));expect(screen.queryByText('STALE')).toBeNull();
  act(()=>bridge.progress!({payload:{request_id:input.request_id,phase:'translating',text:'Tomorrow'}}));expect(screen.getByText('Tomorrow')).toBeTruthy();expect((screen.getByRole('button',{name:'번역 복사'}) as HTMLButtonElement).disabled).toBe(true);
  await act(async()=>pending.resolve({request_id:input.request_id,status:'done',text:'I will check tomorrow.'}));fireEvent.click(screen.getByRole('button',{name:'번역 복사'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:'I will check tomorrow.'}));expect(bridge.invoke.mock.calls.some(([name])=>name==='library_request')).toBe(false);
 });
 it('edits cancel the exact older request and ignore a delayed final answer',async()=>{
  const pending=deferred();bridge.invoke.mockImplementation(command=>command==='compose_translation'?pending.promise:Promise.resolve());render(<SpeakingComposer languages={['ko','en']} disabled={false}/>);open();
  fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'old draft'}});fireEvent.click(screen.getByRole('button',{name:'번역'}));const input=bridge.invoke.mock.calls.find(([c])=>c==='compose_translation')![1].request;
  fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'latest draft'}});expect(bridge.invoke).toHaveBeenCalledWith('cancel_composer',{requestId:input.request_id});await act(async()=>pending.resolve({request_id:input.request_id,status:'done',text:'OLD RESULT'}));expect(screen.queryByText('OLD RESULT')).toBeNull();expect(JSON.parse(localStorage.getItem('yeoul-speaking-draft')!).text).toBe('latest draft');
 });
 it('closing, scope changes, and unmount cancel independently of meeting-note generation',async()=>{
  bridge.invoke.mockImplementation(command=>command==='compose_translation'?new Promise(()=>{}):Promise.resolve());const view=render(<SpeakingComposer languages={['ko','en']} disabled={false} sessionId="a"/>);open();fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'draft'}});fireEvent.click(screen.getByRole('button',{name:'번역'}));
  view.rerender(<SpeakingComposer languages={['ko','en']} disabled={false} sessionId="b"/>);await waitFor(()=>expect(bridge.invoke.mock.calls.filter(([c])=>c==='cancel_composer')).toHaveLength(1));fireEvent.click(screen.getByRole('button',{name:'번역'}));fireEvent.keyDown(screen.getByRole('textbox',{name:'발언 준비 원문'}),{key:'Escape'});expect(screen.getByText('발언 준비').closest('details')!.open).toBe(false);expect(document.activeElement).toBe(screen.getByText('발언 준비'));
  open();fireEvent.click(screen.getByRole('button',{name:'번역'}));view.unmount();expect(bridge.invoke.mock.calls.filter(([c])=>c==='cancel_composer')).toHaveLength(3);expect(bridge.invoke.mock.calls.some(([c])=>c==='cancel_notes')).toBe(false);
 });
 it('restores the original draft, reverses selected languages, and offers retry for truncated results',async()=>{
  localStorage.setItem('yeoul-speaking-draft',JSON.stringify({source:'bn',text:'আগামীকাল'}));bridge.invoke.mockImplementation((name,args)=>name==='compose_translation'?Promise.resolve({request_id:args.request.request_id,status:'truncated',text:'partial'}):Promise.resolve());render(<SpeakingComposer languages={['ko','bn']} disabled={false}/>);open();expect((screen.getByRole('textbox',{name:'발언 준비 원문'}) as HTMLTextAreaElement).value).toBe('আগামীকাল');expect(screen.getByText('한국어',{selector:'.composer-language-pair > span'})).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'번역'}));await screen.findByText(/길이 제한에 도달/);expect((screen.getByRole('button',{name:'번역 복사'}) as HTMLButtonElement).disabled).toBe(true);fireEvent.change(screen.getByRole('combobox',{name:'발언 준비 입력 언어'}),{target:{value:'ko'}});expect(screen.queryByText('partial')).toBeNull();expect(screen.getByText('বাংলা',{selector:'.composer-language-pair > span'})).toBeTruthy();
 });
 it('keeps the draft after a model error and refuses a mismatched final request id',async()=>{
  bridge.invoke.mockImplementation(name=>name==='compose_translation'?Promise.resolve({request_id:'wrong',status:'done',text:'STALE'}):Promise.resolve());render(<SpeakingComposer languages={['en','km']} disabled={false}/>);open();fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'Keep me'}});fireEvent.click(screen.getByRole('button',{name:'번역'}));await screen.findByRole('alert');expect(screen.queryByText('STALE')).toBeNull();expect((screen.getByRole('textbox',{name:'발언 준비 원문'}) as HTMLTextAreaElement).value).toBe('Keep me');
 });
 it('swaps source and target languages with one click',()=>{
  render(<SpeakingComposer languages={['ko','en']} disabled={false}/>);open();
  expect(screen.getByText('English',{selector:'.composer-language-pair > span'})).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'입력·번역 언어 바꾸기'}));
  expect((screen.getByRole('combobox',{name:'발언 준비 입력 언어'}) as HTMLSelectElement).value).toBe('en');
  expect(screen.getByText('한국어',{selector:'.composer-language-pair > span'})).toBeTruthy();
 });
 it('ignores Escape while Korean IME is composing',()=>{
  const onClose=vi.fn();
  render(<SpeakingComposer languages={['ko','en']} disabled={false} panel={{open:true,onClose}}/>);
  const input=screen.getByRole('textbox',{name:'발언 준비 원문'});
  fireEvent.keyDown(input,{key:'Escape',isComposing:true});
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(input,{key:'Escape'});
  expect(onClose).toHaveBeenCalledOnce();
 });
});
