import React,{useState} from "react";
import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,describe,expect,it,vi} from "vitest";
import {MeetingTools,CaptionAnnotationControls} from "./MeetingTools";
import {AnnotationState,emptyAnnotations,annotatedSpeaker} from "./annotations";
const captions=[{key:"s:a",number:1,text:"first turn",time:"00:00"},{key:"s:b",number:2,text:"second turn",time:"00:01"}];
it('keeps speaker name focus during saving and prevents duplicate submissions',async()=>{
 let settle!:(value:AnnotationState)=>void;
 const update=vi.fn(()=>new Promise<AnnotationState>(resolve=>{settle=resolve;}));
 function PendingSave(){
  const [state,setState]=useState(emptyAnnotations()),[saving,setSaving]=useState(false);
  return <MeetingTools scope={{key:'m',meetingId:'m',persistent:true}} state={state} captions={captions} onJump={vi.fn()} disabled={saving} update={async()=>{
   setSaving(true);try{const next=await update();setState(next);return next;}finally{setSaving(false);}
  }}/>;
 }
 render(<PendingSave/>);fireEvent.click(screen.getByText('메모·화자·중요 표시'));fireEvent.click(screen.getByRole('button',{name:'화자 관리'}));
 const input=screen.getByRole('textbox',{name:'화자 1 이름'}) as HTMLInputElement;
 input.focus();fireEvent.change(input,{target:{value:'민수'}});const form=input.closest('form')!;fireEvent.submit(form);
 expect(input.disabled).toBe(false);expect(input.readOnly).toBe(true);expect(document.activeElement).toBe(input);
 fireEvent.submit(form);expect(update).toHaveBeenCalledTimes(1);
 await act(async()=>settle({...emptyAnnotations(),revision:1,aliases:{'1':'민수'}}));
 expect(input.readOnly).toBe(false);expect(document.activeElement).toBe(input);expect(input.value).toBe('민수');
});
afterEach(()=>{cleanup();localStorage.clear();vi.useRealTimers();});
it.each([{moved:false,remaining:1,blurBefore:false},{moved:false,remaining:2,blurBefore:false},{moved:true,remaining:1,blurBefore:false},{moved:false,remaining:2,blurBefore:true},{moved:true,remaining:2,blurBefore:false,inside:true}])('restores merge focus without stealing a new focus destination (%j)',async({moved,remaining,blurBefore,inside=false})=>{
 let settle!:(value:AnnotationState)=>void;
 function PendingMerge(){
  const [state,setState]=useState(emptyAnnotations()),[saving,setSaving]=useState(false);
  return <><button>다른 도구</button><MeetingTools scope={{key:'m',meetingId:'m',persistent:true}} state={state} captions={remaining===2?[...captions,{key:'s:c',number:3,text:'third turn',time:'00:02'}]:captions} onJump={vi.fn()} disabled={saving} update={async()=>{
   setSaving(true);try{const next=await new Promise<AnnotationState>(resolve=>{settle=resolve;});setState(next);return next;}finally{setSaving(false);}
  }}/></>;
 }
 render(<PendingMerge/>);fireEvent.click(screen.getByText('메모·화자·중요 표시'));fireEvent.click(screen.getByRole('button',{name:'화자 관리'}));
 const from=screen.getByLabelText('합칠 화자'),into=screen.getByLabelText('남길 화자');
 fireEvent.change(from,{target:{value:'2'}});fireEvent.change(into,{target:{value:'1'}});from.focus();if(blurBefore)from.blur();fireEvent.click(screen.getByRole('button',{name:'선택한 화자 합치기'}));
 from.blur();const other=inside?screen.getByRole('textbox',{name:'화자 1 이름'}):screen.getByRole('button',{name:'다른 도구'});if(moved)other.focus();
 await act(async()=>settle({...emptyAnnotations(),revision:1,merges:{'2':1}}));
 expect(document.activeElement).toBe(moved?other:remaining===2?from:screen.getByRole('textbox',{name:'화자 1 이름'}));
});
describe("meeting tools",()=>{
 it("preserves an unsaved memo when switching tools and retries failed autosave without losing its draft",async()=>{
  const update=vi.fn().mockRejectedValueOnce(new Error("offline")).mockImplementation(async op=>({...emptyAnnotations(),revision:1,raw_notes:op.text}));
  render(<MeetingTools scope={{key:"s",sessionId:"s",persistent:false}} state={emptyAnnotations()} captions={captions} update={update} onJump={vi.fn()}/>);
  fireEvent.click(screen.getByText("메모·화자·중요 표시"));
  fireEvent.change(screen.getByRole("textbox",{name:"개인 메모"}),{target:{value:"keep my draft"}});
  fireEvent.click(screen.getByRole("button",{name:"화자 관리"}));
  fireEvent.click(screen.getByRole("button",{name:"내 메모"}));
  expect((screen.getByRole("textbox",{name:"개인 메모"}) as HTMLTextAreaElement).value).toBe("keep my draft");
  await screen.findByText(/저장하지 못했습니다/);
  expect((screen.getByRole("textbox",{name:"개인 메모"}) as HTMLTextAreaElement).value).toBe("keep my draft");
  fireEvent.click(screen.getByRole("button",{name:"지금 저장"}));
  await screen.findByText("이번 회의에 보관됨");expect(update).toHaveBeenLastCalledWith({type:"save_raw_notes",text:"keep my draft"});
 });
 it("offers aliases, merging, undo, bookmarked navigation and restores local drafts",async()=>{
  localStorage.setItem("yeoul-memo-recovery:m","recovered memo");const update=vi.fn().mockResolvedValue(emptyAnnotations()),jump=vi.fn();
  render(<MeetingTools scope={{key:"m",meetingId:"m",persistent:true}} state={{...emptyAnnotations(),bookmarks:["s:b"],can_undo:true,last_change:"화자 이름"}} captions={captions} update={update} onJump={jump}/>);
  fireEvent.click(screen.getByText("메모·화자·중요 표시"));
  expect((screen.getByRole("textbox",{name:"개인 메모"}) as HTMLTextAreaElement).value).toBe("recovered memo");
  fireEvent.click(screen.getByRole("button",{name:"화자 관리"}));
  fireEvent.change(screen.getByRole("textbox",{name:"화자 1 이름"}),{target:{value:"민수"}});
  fireEvent.click(screen.getByRole("button",{name:"화자 1 이름 저장"}));expect(update).toHaveBeenCalledWith({type:"rename_speaker",speaker_id:1,name:"민수"});
  fireEvent.change(screen.getByLabelText("합칠 화자"),{target:{value:"2"}});fireEvent.change(screen.getByLabelText("남길 화자"),{target:{value:"1"}});fireEvent.click(screen.getByRole("button",{name:"선택한 화자 합치기"}));
  expect(update).toHaveBeenCalledWith({type:"merge_speaker",from_id:2,into_id:1});
  fireEvent.click(screen.getByRole("button",{name:/이전 변경 되돌리기/}));expect(update).toHaveBeenCalledWith({type:"undo"});
  fireEvent.click(screen.getByRole("button",{name:"중요 표시 (1)"}));fireEvent.click(screen.getByRole("button",{name:/second turn/}));expect(jump).toHaveBeenCalledWith("s:b");
 });
 it("changes one utterance without changing automatic identity and supports automatic reset",()=>{
  const update=vi.fn().mockResolvedValue(emptyAnnotations());const state={...emptyAnnotations(),aliases:{"1":"민수"},merges:{"2":1},overrides:{"s:a":null}};
  expect(annotatedSpeaker("s:b",2,"matched",state).label).toBe("민수 · 화자 1");expect(annotatedSpeaker("s:a",1,"matched",state).id).toBeNull();
  render(<CaptionAnnotationControls caption={captions[0]} state={state} numbers={[1,2]} update={update}/>);
  fireEvent.click(screen.getByRole("button",{name:"00:00 자막 화자 수정"}));fireEvent.change(screen.getByLabelText("00:00 발화 화자"),{target:{value:"automatic"}});
  expect(update).toHaveBeenCalledWith({type:"assign_caption",caption_key:"s:a",automatic:true});
  fireEvent.click(screen.getByRole("button",{name:"00:00 자막 중요 표시"}));expect(update).toHaveBeenCalledWith({type:"bookmark",caption_key:"s:a",enabled:true});
 });
});

it.each([true,false])('returns undo focus to a useful remaining control (%s)',async historyRemains=>{
 let settle!:(value:AnnotationState)=>void;
 function PendingUndo(){
  const [state,setState]=useState({...emptyAnnotations(),can_undo:true}),[saving,setSaving]=useState(false);
  return <section role="dialog" aria-label="시험 보관함" tabIndex={-1}><MeetingTools scope={{key:'m',meetingId:'m',persistent:true}} state={state} captions={captions} onJump={vi.fn()} disabled={saving} update={async()=>{
   setSaving(true);try{const next=await new Promise<AnnotationState>(resolve=>{settle=resolve;});setState(next);return next;}finally{setSaving(false);}
  }}/></section>;
 }
 render(<PendingUndo/>);fireEvent.click(screen.getByText('메모·화자·중요 표시'));fireEvent.click(screen.getByRole('button',{name:'화자 관리'}));
 const undo=screen.getByRole('button',{name:'이전 변경 되돌리기'});undo.focus();fireEvent.click(undo);(screen.getByRole('dialog') as HTMLElement).focus();
 await act(async()=>settle({...emptyAnnotations(),revision:1,can_undo:historyRemains}));
 expect(document.activeElement).toBe(historyRemains?undo:screen.getByRole('textbox',{name:'화자 1 이름'}));
});
it('saves personal memo immediately on Cmd/Ctrl+S',async()=>{
 const update=vi.fn().mockImplementation(async op=>({...emptyAnnotations(),revision:1,raw_notes:op.text}));
 render(<MeetingTools scope={{key:'m',meetingId:'m',persistent:true}} state={emptyAnnotations()} captions={captions} update={update} onJump={vi.fn()}/>);
 fireEvent.click(screen.getByText('메모·화자·중요 표시'));
 const memo=screen.getByRole('textbox',{name:'개인 메모'});
 fireEvent.change(memo,{target:{value:'instant save'}});
 fireEvent.keyDown(memo,{key:'s',metaKey:true});
 await waitFor(()=>expect(update).toHaveBeenCalledWith({type:'save_raw_notes',text:'instant save'}));
});
