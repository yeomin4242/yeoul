import React,{useState} from "react";
import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,beforeEach,describe,expect,it,vi} from "vitest";
const rpc=vi.hoisted(()=>vi.fn());vi.mock("@tauri-apps/api/core",()=>({invoke:rpc}));
import {NoteTemplates,NoteTemplate} from "./NoteTemplates";
const builtin:NoteTemplate={id:"technical",revision:0,builtin:true,archived:false,name:"기술 검토",description:"",sections:[{title:"비교",guidance:"수치 보존"},{title:"결정",guidance:""}]};
function Harness(){const[value,setValue]=useState("template:technical");return <NoteTemplates value={value} onChange={setValue} language="ko" disabled={false} onDirty={()=>{}}/>;}
beforeEach(()=>{rpc.mockReset();rpc.mockImplementation((_command,args)=>args.request.op==="templates"?Promise.resolve([builtin]):Promise.resolve({id:"custom-1",revision:1,builtin:false,archived:false,...args.request.template}));});
afterEach(cleanup);
describe("note templates",()=>{
 it("previews literal sections, copies a builtin and saves the edited order without generating notes",async()=>{
  render(<Harness/>);await screen.findByRole("option",{name:"기술 검토"});
  fireEvent.click(screen.getByText("템플릿 구성 미리보기"));expect(screen.getByText("수치 보존")).toBeTruthy();
  fireEvent.click(screen.getByText("내 템플릿 관리"));fireEvent.click(screen.getByRole("button",{name:"선택한 템플릿 복사"}));
  expect((screen.getByLabelText("템플릿 이름") as HTMLInputElement).value).toBe("기술 검토 사본");
  fireEvent.change(screen.getByLabelText("템플릿 이름"),{target:{value:"팀 기술 검토"}});
  fireEvent.click(screen.getByRole("button",{name:"항목 2 위로"}));fireEvent.click(screen.getByRole("button",{name:"템플릿 저장"}));
  await waitFor(()=>expect(rpc).toHaveBeenCalledWith("library_request",{request:{op:"save_template",template:{name:"팀 기술 검토",description:"",sections:[{title:"결정",guidance:""},{title:"비교",guidance:"수치 보존"}]}}}));
  expect(rpc.mock.calls.some(([,a])=>a.request.op==="generate")).toBe(false);
 });
 it("preserves the dirty draft after a stale revision rejection",async()=>{
  const custom={...builtin,id:"custom-1",builtin:false,revision:3};
  rpc.mockImplementation((_c,a)=>a.request.op==="templates"?Promise.resolve([custom]):Promise.reject(new Error("템플릿이 먼저 변경되었습니다.")));
  render(<NoteTemplates value="template:custom-1" language="ko" disabled={false} onChange={()=>{}} onDirty={()=>{}}/>);
  await screen.findByRole("option",{name:"기술 검토 · 내 템플릿"});fireEvent.click(screen.getByText("내 템플릿 관리"));fireEvent.click(screen.getByRole("button",{name:"선택한 템플릿 수정"}));
  fireEvent.change(screen.getByLabelText("템플릿 이름"),{target:{value:"남겨야 할 입력"}});fireEvent.click(screen.getByRole("button",{name:"템플릿 저장"}));
  await screen.findByRole("alert");expect((screen.getByLabelText("템플릿 이름") as HTMLInputElement).value).toBe("남겨야 할 입력");
  expect(rpc).toHaveBeenCalledWith("library_request",{request:expect.objectContaining({op:"save_template",expected_revision:3,template_id:"custom-1"})});
 });
 it("hides and restores a custom layout with optimistic revision checking",async()=>{
  const custom={...builtin,id:"custom-1",builtin:false,revision:2};let current=custom;
  rpc.mockImplementation((_c,a)=>{if(a.request.op==="templates")return Promise.resolve([current]);current={...current,archived:a.request.archived,revision:current.revision+1};return Promise.resolve(current);});
  render(<NoteTemplates value="template:custom-1" language="ko" disabled={false} onChange={()=>{}} onDirty={()=>{}}/>);
  await screen.findByRole("option",{name:"기술 검토 · 내 템플릿"});fireEvent.click(screen.getByText("내 템플릿 관리"));fireEvent.click(screen.getByRole("button",{name:"목록에서 숨기기"}));
  await waitFor(()=>expect(current.archived).toBe(true));fireEvent.click(screen.getByRole("button",{name:"숨긴 템플릿 보기"}));fireEvent.click(screen.getByRole("button",{name:"다시 표시"}));
  await waitFor(()=>expect(current.archived).toBe(false));expect(rpc).toHaveBeenCalledWith("library_request",{request:{op:"archive_template",template_id:"custom-1",expected_revision:3,archived:false}});
 });
});
