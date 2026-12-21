import React,{useState} from 'react';
import {act,cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn(async()=>()=>{})}));
import {MeetingWorkbench,type ToolPanel} from './MeetingWorkbench';
import {SpeakingComposer} from './SpeakingComposer';
import {LiveQuestions} from './LiveQuestions';
function Memo({panel}:{panel:ToolPanel}){const [text,setText]=useState('');return <textarea aria-label="내 메모" value={text} onChange={e=>setText(e.target.value)} onKeyDown={e=>{if(e.key==='Escape')panel.onClose();}}/>;}
function tools(){return render(<MeetingWorkbench memo={panel=><Memo panel={panel}/>} question={panel=><LiveQuestions panel={panel} sessionId="live" available captionKeys={[]} onReference={()=>{}}/>} compose={panel=><SpeakingComposer panel={panel} languages={['ko','en']} disabled={false} sessionId="live"/>}/>);}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockResolvedValue(undefined);localStorage.clear();});afterEach(cleanup);
it('opens one tool at a time, preserves drafts, and returns Escape focus to the actual trigger',()=>{
 const {container}=tools();expect(screen.queryByRole('textbox')).toBeNull();
 const memo=screen.getByRole('button',{name:'메모·화자·중요 표시'});fireEvent.click(memo);
 const field=screen.getByRole('textbox',{name:'내 메모'});expect(document.activeElement).toBe(field);fireEvent.change(field,{target:{value:'Keep my notes'}});
 const compose=screen.getByRole('button',{name:'발언 번역'});fireEvent.click(compose);
 expect(memo.getAttribute('aria-expanded')).toBe('false');expect(compose.getAttribute('aria-expanded')).toBe('true');expect(container.querySelectorAll('.workbench-panel:not([hidden])')).toHaveLength(1);
 fireEvent.click(memo);expect((screen.getByRole('textbox',{name:'내 메모'}) as HTMLTextAreaElement).value).toBe('Keep my notes');
 fireEvent.keyDown(screen.getByRole('textbox'),{key:'Escape'});expect(document.activeElement).toBe(memo);expect(screen.queryByRole('textbox')).toBeNull();
});
it('switching away cancels the exact translation request and ignores its late result while retaining the draft',async()=>{
 let finish!:(value:unknown)=>void;bridge.invoke.mockImplementation(name=>name==='compose_translation'?new Promise(resolve=>{finish=resolve;}):Promise.resolve());tools();
 fireEvent.click(screen.getByRole('button',{name:'발언 번역'}));fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'내일 확인할게요'}});fireEvent.click(screen.getByRole('button',{name:'번역'}));
 const request=bridge.invoke.mock.calls.find(([name])=>name==='compose_translation')![1].request;
 fireEvent.click(screen.getByRole('button',{name:'회의 중 질문'}));expect(bridge.invoke).toHaveBeenCalledWith('cancel_composer',{requestId:request.request_id});
 await act(async()=>finish({request_id:request.request_id,status:'done',text:'STALE RESULT'}));
 fireEvent.click(screen.getByRole('button',{name:'발언 번역'}));expect(screen.queryByText('STALE RESULT')).toBeNull();expect((screen.getByRole('textbox',{name:'발언 준비 원문'}) as HTMLTextAreaElement).value).toBe('내일 확인할게요');
});
it('closing a question cancels its exact request, keeps the question and restores the opener',async()=>{
 let finish!:(value:unknown)=>void;bridge.invoke.mockImplementation(name=>name==='ask_live'?new Promise(resolve=>{finish=resolve;}):Promise.resolve());tools();
 const opener=screen.getByRole('button',{name:'회의 중 질문'});fireEvent.click(opener);const input=screen.getByRole('textbox',{name:'회의 중 질문 내용'});fireEvent.change(input,{target:{value:'What was agreed?'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));
 const request=bridge.invoke.mock.calls.find(([name])=>name==='ask_live')![1].request;
 fireEvent.click(screen.getByRole('button',{name:'도구 닫기'}));expect(bridge.invoke).toHaveBeenCalledWith('cancel_live_question',{requestId:request.request_id});expect(document.activeElement).toBe(opener);
 await act(async()=>finish({request_id:request.request_id,status:'done',id:'stale',items:[]}));fireEvent.click(opener);expect((screen.getByRole('textbox',{name:'회의 중 질문 내용'}) as HTMLTextAreaElement).value).toBe('What was agreed?');expect(screen.queryByRole('article')).toBeNull();
});

it('contains keyboard focus in the compact editor and restores its trigger on Escape',async()=>{
 tools();const opener=screen.getByRole('button',{name:'메모·화자·중요 표시'});fireEvent.click(opener);
 const dialog=screen.getByRole('dialog',{name:'회의 도구'});expect(dialog.getAttribute('aria-modal')).toBe('true');
 const field=screen.getByRole('textbox',{name:'내 메모'});fireEvent.keyDown(field,{key:'Tab'});expect(document.activeElement).toBe(screen.getByRole('button',{name:'도구 닫기'}));
 fireEvent.keyDown(document.activeElement!,{key:'Escape'});expect(screen.queryByRole('dialog')).toBeNull();expect(document.activeElement).toBe(opener);
});
it('keeps the same draft when the editor switches between sidebar and compact presentation',()=>{
 let listener:()=>void=()=>{};let wide=true;
 vi.stubGlobal('matchMedia',()=>({get matches(){return wide;},addEventListener:(_type:string,callback:()=>void)=>{listener=callback;},removeEventListener:vi.fn()}));
 try{tools();const opener=screen.getByRole('button',{name:'메모·화자·중요 표시'});fireEvent.click(opener);
 expect(screen.getByRole('complementary',{name:'회의 도구'})).toBeTruthy();const field=screen.getByRole('textbox',{name:'내 메모'});fireEvent.change(field,{target:{value:'Same draft on resize'}});
 act(()=>{wide=false;listener();});expect(screen.getByRole('dialog',{name:'회의 도구'})).toBeTruthy();expect((screen.getByRole('textbox',{name:'내 메모'}) as HTMLTextAreaElement).value).toBe('Same draft on resize');
 act(()=>{wide=true;listener();});expect(screen.getByRole('complementary',{name:'회의 도구'})).toBeTruthy();expect((screen.getByRole('textbox',{name:'내 메모'}) as HTMLTextAreaElement).value).toBe('Same draft on resize');
 fireEvent.click(screen.getByRole('button',{name:'도구 닫기'}));expect(document.activeElement).toBe(opener);
 }finally{vi.unstubAllGlobals();}
});

it('closes the current tool when returning to preparation without throwing away the composer draft',()=>{
 const renderTools=(resetKey:number)=><MeetingWorkbench resetKey={resetKey} compose={panel=><SpeakingComposer panel={panel} languages={['ko','en']} disabled={false}/>}/>;
 const view=render(renderTools(0));fireEvent.click(screen.getByRole('button',{name:'발언 번역'}));fireEvent.change(screen.getByRole('textbox',{name:'발언 준비 원문'}),{target:{value:'Keep prepared speech'}});
 view.rerender(renderTools(1));expect(screen.queryByRole('dialog',{name:'회의 도구'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'발언 번역'}));expect((screen.getByRole('textbox',{name:'발언 준비 원문'})as HTMLTextAreaElement).value).toBe('Keep prepared speech');
});

it('honors an initial tool request before any preparation reset',()=>{
 render(<MeetingWorkbench resetKey={0} openRequest={{tool:'memo',sequence:1}} memo={panel=><Memo panel={panel}/>} compose={()=>null}/>);
 expect(screen.getByRole('textbox',{name:'내 메모'})).toBeTruthy();
});
