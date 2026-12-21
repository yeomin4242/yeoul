import React from "react";
import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,beforeEach,describe,expect,it,vi} from "vitest";
const rpc=vi.hoisted(()=>vi.fn());vi.mock("@tauri-apps/api/core",()=>({invoke:rpc}));
import {MeetingQuestions,MeetingAnswer,forgetQuestionDrafts} from "./MeetingQuestions";
const source={id:"E000001",quote:"deadline Friday",reference:"C000001",meeting_id:"a",meeting_title:"검토 회의",kind:"transcript"};
const answer:MeetingAnswer={id:"q1",question:"기한은?",language:"ko",created_at:1792000000,found:true,items:[{text:"기한은 금요일입니다.",sources:[source]}],meetings:[{id:"a",title:"검토 회의",notices:[]}],meeting_ids:["a"],scanned_chunks:1,source_characters:30};
function deferred<T>(){let resolve!:(value:T)=>void;let reject!:(e:Error)=>void;const promise=new Promise<T>((a,b)=>{resolve=a;reject=b;});return{resolve,reject,promise};}
beforeEach(()=>{rpc.mockReset();rpc.mockImplementation((c,a)=>Promise.resolve(c==="library_request"?(a.request.op==="question_history"?{items:[],next_cursor:null}:answer):undefined));});afterEach(()=>{cleanup();forgetQuestionDrafts("a");});
const meetings=[{id:"a",title:"검토 회의"}];
async function open(){fireEvent.click(screen.getByRole("button",{name:"회의에 질문 열기"}));await waitFor(()=>expect(screen.queryByText("질문 기록을 불러오는 중…")).toBeNull());}
describe("meeting questions",()=>{
 it("chooses a question example without submitting the current draft",async()=>{
  render(<MeetingQuestions meetings={meetings} disabled={false} onBusy={()=>{}} onReference={()=>{}}/>);await open();
  fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"아직 보내지 않을 초안"}});
  fireEvent.click(document.querySelector('summary[aria-label="질문 예시"]')!);
  fireEvent.click(screen.getByRole("button",{name:"결정과 이유"}));
  expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe("어떤 결정을 왜 내렸나요?");
  expect(rpc.mock.calls.some(([,args])=>args?.request?.op==="ask")).toBe(false);
 });

 it("opens saved questions with slash, restores the previous input, then runs the saved revision",async()=>{
  const saved={id:"custom-"+"2".repeat(32),name:"Saved deadline",question:"When is the confirmed deadline?",language:"en",usage:"both",favorite:false,builtin:false,archived:false,revision:3};
  rpc.mockImplementation((c,a)=>Promise.resolve(c==="library_request"?a.request.op==="saved_questions"?[saved]:a.request.op==="question_history"?{items:[],next_cursor:null}:{...answer,prompt_snapshot:saved}:undefined));
  render(<MeetingQuestions meetings={meetings} disabled={false} onBusy={()=>{}} onReference={()=>{}}/>);await open();fireEvent.keyDown(screen.getByLabelText("회의 질문"),{key:"/"});await screen.findByRole("option",{name:"Saved deadline"});expect(document.activeElement).toBe(screen.getByLabelText("저장 질문 검색"));
  fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"이전 입력"}});fireEvent.change(screen.getByLabelText("저장 질문 선택"),{target:{value:saved.id}});fireEvent.click(screen.getByRole("button",{name:"질문 불러오기"}));
  expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe(saved.question);await waitFor(()=>expect(document.activeElement).toBe(screen.getByLabelText("회의 질문")));
  fireEvent.click(screen.getByRole("button",{name:"불러오기 전 입력 복원"}));expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe("이전 입력");
  fireEvent.click(screen.getByRole("button",{name:"저장한 질문 열기"}));await screen.findByRole("option",{name:"Saved deadline"});fireEvent.click(screen.getByRole("button",{name:"질문 불러오기"}));fireEvent.click(screen.getByRole("button",{name:"질문하기"}));
  await screen.findByText("기한은 금요일입니다.");expect(rpc).toHaveBeenCalledWith("library_request",{request:{op:"ask",meeting_ids:["a"],prompt_id:saved.id,prompt_revision:3}});expect(screen.getByText(/당시 버전 3/)).toBeTruthy();
 });
 it("sends edited loaded text as an ad hoc question instead of running a different saved definition",async()=>{
  const saved={id:"custom-"+"3".repeat(32),name:"저장한 확인",question:"기한은?",language:"ko",usage:"both",favorite:false,builtin:false,archived:false,revision:1};
  rpc.mockImplementation((c,a)=>Promise.resolve(c==="library_request"?a.request.op==="saved_questions"?[saved]:a.request.op==="question_history"?{items:[],next_cursor:null}:answer:undefined));
  render(<MeetingQuestions meetings={meetings} disabled={false} onBusy={()=>{}} onReference={()=>{}}/>);await open();fireEvent.click(screen.getByRole("button",{name:"저장한 질문 열기"}));await screen.findByRole("option",{name:saved.name});fireEvent.change(screen.getByLabelText("저장 질문 선택"),{target:{value:saved.id}});fireEvent.click(screen.getByRole("button",{name:"질문 불러오기"}));fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"수정한 질문"}});fireEvent.click(screen.getByRole("button",{name:"질문하기"}));
  await screen.findByText("기한은 금요일입니다.");expect(rpc).toHaveBeenCalledWith("library_request",{request:{op:"ask",meeting_ids:["a"],question:"수정한 질문",language:"ko"}});
 });
 it("keeps a scope draft in memory when the collection is closed, and forgets it after permanent deletion",async()=>{
  const props={meetings,disabled:false,onBusy:()=>{},onReference:()=>{}};
  const view=render(<MeetingQuestions {...props}/>);await open();fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"다음에 이어서 질문"}});view.unmount();
  const again=render(<MeetingQuestions {...props}/>);await open();expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe("다음에 이어서 질문");again.unmount();forgetQuestionDrafts("a");
  render(<MeetingQuestions {...props}/>);await open();expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe("");
 });
 it("submits an explicit scope, reveals exact quotes, jumps to source and copies the answer",async()=>{
  const reference=vi.fn();render(<MeetingQuestions meetings={meetings} disabled={false} onBusy={()=>{}} onReference={reference}/>);await open();
  fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"기한은?"}});fireEvent.click(screen.getByRole("button",{name:"질문하기"}));
  await screen.findByText("기한은 금요일입니다.");expect(rpc).toHaveBeenCalledWith("library_request",{request:{op:"ask",meeting_ids:["a"],question:"기한은?",language:"ko"}});
  fireEvent.click(screen.getByRole("button",{name:"새 답변으로 이동"}));expect(document.activeElement?.getAttribute("aria-label")).toBe("질문 답변: 기한은?");
  fireEvent.click(screen.getByText("답변 당시 인용 1개"));expect(screen.getByText("deadline Friday")).toBeTruthy();fireEvent.click(screen.getByRole("button",{name:/검토 회의 · 원문/}));expect(reference).toHaveBeenCalledWith(source);
  fireEvent.click(screen.getByRole("button",{name:"답변 복사"}));await screen.findByRole("button",{name:"답변 복사됨"});expect(rpc).toHaveBeenCalledWith("copy_notes",{text:expect.stringContaining("[검토 회의 · C000001] deadline Friday")});
 });
 it("keeps the question and previous answers on failure, and cancellation uses the native bridge",async()=>{
  const pending=deferred<MeetingAnswer>();const busy=vi.fn();rpc.mockImplementation((c,a)=>c==="library_request"?a.request.op==="question_history"?Promise.resolve({items:[answer],next_cursor:null}):pending.promise:Promise.resolve());
  render(<MeetingQuestions meetings={meetings} disabled={false} onBusy={busy} onReference={()=>{}}/>);await open();fireEvent.click(screen.getByText("답변 당시 인용 1개"));fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"계속 물어보기"}});fireEvent.click(screen.getByRole("button",{name:"질문하기"}));
  expect((screen.getByRole("button",{name:/검토 회의 · 원문/}) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button",{name:"답변 취소"}));expect(rpc).toHaveBeenCalledWith("cancel_notes");await act(async()=>pending.reject(new Error("취소했습니다")));
  expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe("계속 물어보기");expect(screen.getByText("기한은 금요일입니다.")).toBeTruthy();expect(busy).toHaveBeenLastCalledWith(false);
 });
 it("shows an explicit unknown response and loads earlier history without duplicating answers",async()=>{
  rpc.mockImplementation((c,a)=>Promise.resolve(c==="library_request"?a.request.op==="question_history"?a.request.cursor?{items:[{...answer,id:"older"}],next_cursor:null}:{items:[{...answer,found:false,items:[]}],next_cursor:"q1"}:answer:undefined));
  render(<MeetingQuestions meetings={meetings} disabled={false} onBusy={()=>{}} onReference={()=>{}}/>);await open();expect(screen.getByText("선택한 회의 기록에서 확인할 수 없습니다.")).toBeTruthy();fireEvent.click(screen.getByRole("button",{name:"이전 질문 더 보기"}));await screen.findByText("기한은 금요일입니다.");expect(screen.queryByRole("button",{name:"이전 질문 더 보기"})).toBeNull();
 });
 it("does not submit or request history with an empty scope",async()=>{
  render(<MeetingQuestions meetings={[]} disabled={false} onBusy={()=>{}} onReference={()=>{}}/>);await open();expect(screen.queryByLabelText("회의 질문")).toBeNull();expect(screen.getByText("아래 목록에서 질문할 회의를 선택하세요.")).toBeTruthy();expect(rpc).not.toHaveBeenCalled();
 });
});
