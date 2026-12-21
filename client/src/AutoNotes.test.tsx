import React from "react";
import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,describe,expect,it,vi} from "vitest";
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock("@tauri-apps/api/core",()=>({invoke:bridge.invoke}));
import {AutoNotesPanel,AutoNotesStatus} from "./AutoNotes";
const job=(state:AutoNotesStatus["state"],revision=1):AutoNotesStatus=>({state,revision,language:"en",updated_at:1,error:""});
afterEach(()=>{cleanup();bridge.invoke.mockReset();vi.useRealTimers();});
describe("automatic meeting notes",()=>{
 it("loads an ended meeting status and announces completion without opening or replacing the user's screen",async()=>{
  const complete=vi.fn();bridge.invoke.mockResolvedValue(job("completed",3));render(<AutoNotesPanel meetingId="m" onCompleted={complete}/>);
  await screen.findByText("자동 정리 완료");expect(complete).toHaveBeenCalledTimes(1);expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"auto_notes_status",meeting_id:"m"}});
 });
 it("ignores an older in-flight poll after cancel and retains cancelled state when older parent detail arrives",async()=>{
  let resolve!:(v:AutoNotesStatus)=>void;bridge.invoke.mockImplementation((_,{request})=>request.op==="auto_notes_status"?new Promise<AutoNotesStatus>(r=>{resolve=r;}):Promise.resolve(job("cancelled",3)));
  const complete=vi.fn();const view=render(<AutoNotesPanel meetingId="m" initial={job("running",2)} onCompleted={complete}/>);
  fireEvent.click(screen.getByRole("button",{name:"자동 정리 취소"}));await screen.findByText("자동 정리 취소됨");await act(async()=>resolve(job("completed",2)));expect(complete).not.toHaveBeenCalled();
  view.rerender(<AutoNotesPanel meetingId="m" initial={job("running",2)} onCompleted={complete}/>);expect(screen.getByText("자동 정리 취소됨")).toBeTruthy();
 });
 it("returns focus to the next action when background completion removes the focused cancel button",async()=>{
  let resolve!:(v:AutoNotesStatus)=>void;bridge.invoke.mockReturnValue(new Promise<AutoNotesStatus>(r=>{resolve=r;}));
  const read=vi.fn();render(<AutoNotesPanel meetingId="m" initial={job("running",1)} onCompleted={vi.fn()} onRead={read}/>);
  screen.getByRole("button",{name:"자동 정리 취소"}).focus();await act(async()=>resolve(job("completed",2)));
  expect(document.activeElement).toBe(screen.getByRole("button",{name:"정리본으로 이동"}));
 });
 it("retries a failed job and polls until completed, retaining safe errors",async()=>{
  vi.useFakeTimers();bridge.invoke.mockImplementation((_,{request})=>Promise.resolve(request.op==="retry_auto_notes"?job("queued",3):job("completed",4)));const complete=vi.fn();render(<AutoNotesPanel meetingId="m" initial={{...job("failed",2),error:"이전 기록은 유지됩니다."}} onCompleted={complete}/>);
  fireEvent.click(screen.getByRole("button",{name:"자동 정리 다시 시도"}));await act(async()=>{await Promise.resolve();await Promise.resolve();});expect(complete).toHaveBeenCalledTimes(1);expect(screen.getByText("자동 정리 완료")).toBeTruthy();
 });
 it("checks server state after an ambiguous retry failure without submitting the job twice",async()=>{
  bridge.invoke.mockImplementation((_,{request})=>request.op==="retry_auto_notes"?Promise.reject("connection closed after enqueue"):Promise.resolve(job("completed",4)));
  const complete=vi.fn();render(<AutoNotesPanel meetingId="m" initial={job("failed",2)} onCompleted={complete}/>);fireEvent.click(screen.getByRole("button",{name:"자동 정리 다시 시도"}));await screen.findByText("자동 정리 완료");
  expect(complete).toHaveBeenCalledTimes(1);expect(bridge.invoke.mock.calls.filter(([,args])=>args.request.op==="retry_auto_notes")).toHaveLength(1);
 });
 it("stops showing a queued job when the server reports that its record no longer exists",async()=>{
  bridge.invoke.mockResolvedValue(null);const view=render(<AutoNotesPanel meetingId="m" initial={job("queued",1)} onCompleted={vi.fn()}/>);
  await waitFor(()=>expect(screen.queryByRole("region",{name:"자동 회의록 정리"})).toBeNull());expect(view.container.textContent).toBe("");
 });
 it("does not deliver delayed command completion after navigation to another meeting",async()=>{
  let resolve!:(v:AutoNotesStatus)=>void;bridge.invoke.mockImplementation((_,{request})=>request.op==="cancel_auto_notes"?new Promise<AutoNotesStatus>(r=>{resolve=r;}):Promise.resolve(job("running",1)));const complete=vi.fn();const view=render(<AutoNotesPanel meetingId="m" initial={job("running",1)} onCompleted={complete}/>);fireEvent.click(screen.getByRole("button",{name:"자동 정리 취소"}));view.unmount();await act(async()=>resolve(job("completed",2)));expect(complete).not.toHaveBeenCalled();
 });
});
