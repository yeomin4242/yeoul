import React from "react";
import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,beforeEach,describe,expect,it,vi} from "vitest";
const rpc=vi.hoisted(()=>vi.fn());vi.mock("@tauri-apps/api/core",()=>({invoke:rpc}));
import {SavedQuestions,SavedQuestion} from "./SavedQuestions";
const original:SavedQuestion={id:"custom-"+"1".repeat(32),revision:1,builtin:false,archived:false,name:"기한 확인",question:"담당자와 확정된 기한을 확인해 주세요.",language:"en",usage:"both",favorite:false};
let records:SavedQuestion[];
const props=()=>({open:true,onClose:vi.fn(),currentQuestion:"내가 입력한 질문",language:"ko" as const,count:1,disabled:false,onLoad:vi.fn(),onChanged:vi.fn(),onEditing:vi.fn()});
beforeEach(()=>{
 records=[{...original}];rpc.mockReset();rpc.mockImplementation((_c,a)=>{
  const v=a.request;if(v.op==="saved_questions")return Promise.resolve(records);
  const current=records.find(p=>p.id===v.prompt_id);
  if(v.op==="save_saved_question"){const item:SavedQuestion={...original,...current,id:v.prompt_id,revision:current?current.revision+1:1,...v.prompt};records=[item,...records.filter(p=>p.id!==item.id)];return Promise.resolve(item);}
  if(v.op==="archive_saved_question"){if(!current)throw new Error("missing saved question");const item={...current,archived:v.archived,revision:current.revision+1};records=records.map(p=>p.id===item.id?item:p);return Promise.resolve(item);}
  return Promise.resolve();
 });
});
afterEach(()=>{const cancel=screen.queryByRole("button",{name:"편집 취소"});if(cancel)fireEvent.click(cancel);cleanup();});
async function choose(){await screen.findByRole("option",{name:"기한 확인"});fireEvent.change(screen.getByLabelText("저장 질문 선택"),{target:{value:original.id}});}
describe("saved questions",()=>{
 it("saves a multiple-meeting question without silently loading it into the current single meeting",async()=>{
  const p=props();render(<SavedQuestions {...p}/>);fireEvent.click(screen.getByRole("button",{name:"현재 입력으로 새 질문"}));fireEvent.change(screen.getByLabelText("저장 질문 이름"),{target:{value:"여러 회의 비교"}});fireEvent.change(screen.getByLabelText("저장 질문 사용 범위"),{target:{value:"multiple"}});fireEvent.click(screen.getByRole("button",{name:"질문 저장"}));await screen.findByText("질문을 저장했습니다. 설정한 회의 범위에서 불러올 수 있습니다.");expect(p.onLoad).not.toHaveBeenCalled();expect(p.onChanged).toHaveBeenCalled();
 });
 it("searches question text, previews language and loads the exact saved definition",async()=>{
  const p=props();render(<SavedQuestions {...p}/>);await choose();fireEvent.change(screen.getByLabelText("저장 질문 검색"),{target:{value:"담당자"}});expect(screen.getByRole("option",{name:"기한 확인"})).toBeTruthy();fireEvent.click(screen.getByRole("button",{name:"질문 불러오기"}));expect(p.onLoad).toHaveBeenCalledWith(original);
 });
 it("retries an unknown creation outcome with the same identity and keeps its draft",async()=>{
  let first=true;let stored:SavedQuestion|undefined;
  rpc.mockImplementation((_c,a)=>{if(a.request.op==="saved_questions")return Promise.resolve([]);stored=stored??{...original,id:a.request.prompt_id,...a.request.prompt};if(first){first=false;return Promise.reject(new Error("응답 연결 끊김"));}return Promise.resolve(stored);});
  const p=props();render(<SavedQuestions {...p}/>);fireEvent.click(screen.getByRole("button",{name:"현재 입력으로 새 질문"}));fireEvent.change(screen.getByLabelText("저장 질문 이름"),{target:{value:"재사용 기한 질문"}});fireEvent.click(screen.getByRole("button",{name:"질문 저장"}));await screen.findByRole("alert");expect((screen.getByLabelText("저장 질문 내용") as HTMLTextAreaElement).value).toBe(p.currentQuestion);
  fireEvent.click(screen.getByRole("button",{name:"질문 저장"}));await waitFor(()=>expect(p.onLoad).toHaveBeenCalled());const calls=rpc.mock.calls.filter(([,a])=>a.request.op==="save_saved_question");expect(calls[0][1]).toEqual(calls[1][1]);expect(calls[0][1].request.prompt_id).toMatch(/^custom-[a-f0-9]{32}$/);
 });
 it("preserves an edited draft across navigation and can turn a stale revision into a new copy",async()=>{
  const p=props();const view=render(<SavedQuestions {...p}/>);await choose();fireEvent.click(screen.getByRole("button",{name:"질문 편집"}));fireEvent.change(screen.getByLabelText("저장 질문 이름"),{target:{value:"보존할 수정"}});view.unmount();
  render(<SavedQuestions {...props()}/>);expect((screen.getByLabelText("저장 질문 이름") as HTMLInputElement).value).toBe("보존할 수정");
  rpc.mockImplementation((_c,a)=>a.request.op==="saved_questions"?Promise.resolve(records):Promise.reject(new Error("다른 변경이 먼저 저장되었습니다.")));
  fireEvent.click(screen.getByRole("button",{name:"질문 저장"}));await screen.findByRole("alert");expect((screen.getByLabelText("저장 질문 이름") as HTMLInputElement).value).toBe("보존할 수정");fireEvent.click(screen.getByRole("button",{name:"새 사본으로 전환"}));expect((screen.getByLabelText("저장 질문 이름") as HTMLInputElement).value).toBe("보존할 수정 사본");
 });
 it("hides and restores definitions with acknowledged revisions and updates favorites",async()=>{
  const p=props();render(<SavedQuestions {...p}/>);await choose();fireEvent.click(screen.getByRole("button",{name:"즐겨찾기"}));await screen.findByRole("button",{name:"즐겨찾기 해제"});expect(p.onChanged).toHaveBeenCalledWith(expect.objectContaining({revision:2,favorite:true}));fireEvent.click(screen.getByRole("button",{name:"목록에서 숨기기"}));await screen.findByText("질문을 숨겼습니다.");fireEvent.click(screen.getByRole("button",{name:"숨긴 질문 보기"}));fireEvent.click(screen.getByRole("button",{name:"다시 표시"}));await screen.findByText("질문을 다시 표시했습니다.");expect(rpc).toHaveBeenCalledWith("library_request",{request:{op:"archive_saved_question",prompt_id:original.id,expected_revision:3,archived:false}});
 });
 it("does not load a multiple-meeting-only definition into a single meeting",async()=>{
  records=[{...original,usage:"multiple"}];render(<SavedQuestions {...props()}/>);await waitFor(()=>expect(rpc).toHaveBeenCalled());fireEvent.click(screen.getByLabelText("현재 범위 밖의 질문도 보기"));fireEvent.change(screen.getByLabelText("저장 질문 선택"),{target:{value:original.id}});expect((screen.getByRole("button",{name:"질문 불러오기"}) as HTMLButtonElement).disabled).toBe(true);
 });
 it("closes on Escape while ignoring IME composition",async()=>{
  const p=props();render(<SavedQuestions {...p}/>);await waitFor(()=>expect(rpc).toHaveBeenCalled());
  const input=screen.getByLabelText("저장 질문 검색");
  fireEvent.keyDown(input,{key:"Escape",isComposing:true});expect(p.onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(input,{key:"Escape"});expect(p.onClose).toHaveBeenCalledOnce();
 });
});
