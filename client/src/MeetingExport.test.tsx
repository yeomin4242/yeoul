import React from "react";
import {act,cleanup,fireEvent,render,screen} from "@testing-library/react";
import {afterEach,beforeEach,describe,expect,it,vi} from "vitest";
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock("@tauri-apps/api/core",()=>({invoke:bridge.invoke}));
import {MeetingExport,ExportDocument} from "./MeetingExport";
const result:ExportDocument={filename:"회의-2026.md",extension:"md",mime:"text/markdown; charset=utf-8",content:"# Notes\n원문\nខ្មែរ বাংলা",bytes:39,counts:{captions:2,screens:0,notes:true,memo:false},revisions:{notes:1,metadata:0,annotations:0}};
const defaults={notes:true,transcript:true,memo:false,screens:false};
function toggle(){fireEvent.click(screen.getByRole("button",{name:"회의 기록 내보내기"}));}
async function prepare(){fireEvent.click(screen.getByRole("button",{name:"내보내기 미리보기"}));await screen.findByRole("button",{name:"파일로 저장"});}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation((name:string)=>Promise.resolve(name==="library_request"?result:{saved:true,filename:result.filename}));});afterEach(cleanup);
describe("portable meeting export",()=>{
 it("previews only on request and sends reviewed bytes to native save or copy; cancellation keeps the preview",async()=>{
  render(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);toggle();expect(bridge.invoke).not.toHaveBeenCalled();await prepare();
  expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"export",meeting_id:"a",format:"markdown",options:defaults}});
  expect(document.activeElement).toBe(screen.getByRole("region",{name:"내보내기 내용 미리보기"}));
  fireEvent.click(screen.getByRole("button",{name:"전체 내용 복사"}));await screen.findByText("미리보기 전체 내용을 복사했습니다.");expect(bridge.invoke).toHaveBeenCalledWith("copy_notes",{text:result.content});
  bridge.invoke.mockImplementation((name:string)=>Promise.resolve(name==="save_meeting_export"?{saved:false}:result));
  fireEvent.click(screen.getByRole("button",{name:"파일로 저장"}));await screen.findByText("저장을 취소했습니다. 미리보기는 유지됩니다.");expect(screen.getByRole("region",{name:"내보내기 내용 미리보기"}).textContent).toBe(result.content);
  expect(bridge.invoke).toHaveBeenCalledWith("save_meeting_export",{document:{filename:result.filename,extension:"md",content:result.content}});
 });
 it("invalidates a prepared file when scope or format changes and retains selections through server failure",async()=>{
  render(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);toggle();await prepare();
  fireEvent.click(screen.getByLabelText("개인 메모",{exact:true}));expect(screen.queryByRole("button",{name:"파일로 저장"})).toBeNull();
  fireEvent.change(screen.getByLabelText("내보내기 파일 형식"),{target:{value:"csv"}});bridge.invoke.mockRejectedValueOnce(new Error("connection lost"));
  fireEvent.click(screen.getByRole("button",{name:"내보내기 미리보기"}));await screen.findByRole("alert");expect((screen.getByLabelText("개인 메모",{exact:true}) as HTMLInputElement).checked).toBe(true);
  await prepare();expect(bridge.invoke).toHaveBeenLastCalledWith("library_request",{request:{op:"export",meeting_id:"a",format:"csv",options:{...defaults,memo:true}}});
 });
 it("ignores a stale response after meeting or revision changes and never writes another meeting",async()=>{
  let resolve!:(value:ExportDocument)=>void;bridge.invoke.mockReturnValueOnce(new Promise<ExportDocument>(yes=>resolve=yes));
  const view=render(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);toggle();fireEvent.click(screen.getByRole("button",{name:"내보내기 미리보기"}));
  view.rerender(<MeetingExport meetingId="b" disabled={false} revisions="1:0:0"/>);await act(async()=>resolve(result));expect(screen.queryByRole("button",{name:"파일로 저장"})).toBeNull();
  await prepare();view.rerender(<MeetingExport meetingId="b" disabled={false} revisions="2:0:0"/>);expect(screen.queryByRole("button",{name:"파일로 저장"})).toBeNull();expect(bridge.invoke.mock.calls.some(([n])=>n==="save_meeting_export")).toBe(false);
 });
 it("saves all content beyond the preview limit and keeps it through a native write failure",async()=>{
  const large={...result,content:"# Meeting\n"+"long text ".repeat(3500),bytes:35010};bridge.invoke.mockResolvedValue(large);
  render(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);toggle();await prepare();expect(screen.getByRole("region",{name:"내보내기 내용 미리보기"}).textContent?.length).toBe(20000);
  bridge.invoke.mockRejectedValueOnce(new Error("disk full"));fireEvent.click(screen.getByRole("button",{name:"파일로 저장"}));await screen.findByRole("alert");expect(screen.getByRole("button",{name:"파일로 저장"})).toBeTruthy();
  bridge.invoke.mockResolvedValueOnce({saved:true,filename:large.filename});fireEvent.click(screen.getByRole("button",{name:"파일로 저장"}));await screen.findByText(`${large.filename} 파일을 저장했습니다.`);
  expect(bridge.invoke).toHaveBeenLastCalledWith("save_meeting_export",{document:{filename:large.filename,extension:large.extension,content:large.content}});
 });
 it("requires at least one content option and blocks export while edits are unsaved",async()=>{
  const view=render(<MeetingExport meetingId="a" disabled={true} revisions="1:0:0"/>);toggle();fireEvent.click(screen.getByRole("button",{name:"내보내기 미리보기"}));expect(bridge.invoke).not.toHaveBeenCalled();
  view.rerender(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);fireEvent.click(screen.getByLabelText("현재 회의록"));fireEvent.click(screen.getByLabelText("원문·번역·화자·중요 표시"));expect((screen.getByRole("button",{name:"내보내기 미리보기"}) as HTMLButtonElement).disabled).toBe(true);
 });
 it("marks copy button visually and closes the export panel on Escape",async()=>{
  render(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);toggle();await prepare();
  fireEvent.click(screen.getByRole("button",{name:"전체 내용 복사"}));await screen.findByText("미리보기 전체 내용을 복사했습니다.");
  expect(screen.getByRole("button",{name:"전체 내용 복사"}).getAttribute("data-copied")).toBe("true");
  fireEvent.keyDown(screen.getByRole("region",{name:"내보내기 내용 미리보기"}),{key:"Escape",isComposing:true});
  expect(screen.getByRole("region",{name:"내보내기 내용 미리보기"})).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("region",{name:"내보내기 내용 미리보기"}),{key:"Escape"});
  expect(screen.queryByRole("region",{name:"내보내기 내용 미리보기"})).toBeNull();
 });
 it("supports SRT and VTT formats and automatically enables transcript when selected",async()=>{
  render(<MeetingExport meetingId="a" disabled={false} revisions="1:0:0"/>);toggle();
  fireEvent.click(screen.getByLabelText("원문·번역·화자·중요 표시"));
  expect((screen.getByLabelText("원문·번역·화자·중요 표시") as HTMLInputElement).checked).toBe(false);
  fireEvent.change(screen.getByLabelText("내보내기 파일 형식"),{target:{value:"srt"}});
  expect((screen.getByLabelText("원문·번역·화자·중요 표시") as HTMLInputElement).checked).toBe(true);
  await prepare();
  expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"export",meeting_id:"a",format:"srt",options:{...defaults,transcript:true}}});
 });
});
