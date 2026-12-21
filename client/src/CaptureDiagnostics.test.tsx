import React from "react";
import {act,cleanup,fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import {afterEach,beforeEach,expect,it,vi} from "vitest";
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock("@tauri-apps/api/core",()=>({invoke:bridge.invoke}));
import {CaptureDiagnostics} from "./CaptureDiagnostics";
const session={phase:"idle",paused:false,micEnabled:true,systemEnabled:true,micStatus:"capture.started",systemStatus:"capture.started"};
const granted={microphone:"granted",screenRecording:true,accessibility:true};
afterEach(cleanup);
beforeEach(()=>bridge.invoke.mockReset());
function toggle(open=true){const details=screen.getByText("연결·권한 확인").closest("details")!;details.open=open;fireEvent(details,new Event("toggle"));}
it("stays quiet until opened and only reads permission metadata",async()=>{
 bridge.invoke.mockResolvedValue(granted);render(<CaptureDiagnostics session={session}/>);
 expect(bridge.invoke).not.toHaveBeenCalled();expect(screen.queryByLabelText("권한 조회 결과")).toBeNull();
 toggle();await screen.findByLabelText("권한 조회 결과");expect(bridge.invoke.mock.calls).toEqual([["capture_permissions"]]);
 expect(screen.getByRole("status").textContent).toBe("권한 확인 완료");
 expect(screen.getByText("연결 전")).toBeTruthy();expect(screen.getAllByText("시작 전")).toHaveLength(2);expect(screen.queryByText("캡처 켜짐")).toBeNull();
});
it("keeps missing screen evidence distinct from denial and restriction",async()=>{
 bridge.invoke.mockResolvedValue({microphone:"restricted",screenRecording:false,accessibility:null});render(<CaptureDiagnostics session={session}/>);toggle();
 const results=await screen.findByLabelText("권한 조회 결과");expect(within(results).getByText("사용 제한됨")).toBeTruthy();expect(within(results).getByText("설정 확인")).toBeTruthy();expect(within(results).getByText("미확인")).toBeTruthy();expect(within(results).queryByText("허용됨")).toBeNull();
 expect(screen.getByText(/실제 시스템 오디오 수신은 다를 수/)).toBeTruthy();
});
it("discards stale permission responses after closing and reopening",async()=>{
 let finish:(value:unknown)=>void=()=>{};
 bridge.invoke.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;})).mockResolvedValue({microphone:"denied",screenRecording:false,accessibility:false});
 render(<CaptureDiagnostics session={session}/>);toggle();await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledTimes(1));toggle(false);toggle();
 await screen.findByText("허용 필요");await act(async()=>finish(granted));expect(screen.queryByText("허용됨")).toBeNull();expect(screen.getByText("허용 필요")).toBeTruthy();
});
it("refreshes explicitly and opens settings only on the separate button",async()=>{
 bridge.invoke.mockResolvedValueOnce(granted).mockResolvedValueOnce({microphone:"notDetermined",screenRecording:false,accessibility:false}).mockResolvedValue(undefined);
 render(<CaptureDiagnostics session={session}/>);toggle();await screen.findByLabelText("권한 조회 결과");
 fireEvent.click(screen.getByRole("button",{name:"권한 다시 확인"}));await screen.findByText("아직 선택 안 함");
 expect(bridge.invoke.mock.calls).toEqual([["capture_permissions"],["capture_permissions"]]);fireEvent.click(screen.getByRole("button",{name:"시스템 설정"}));expect(bridge.invoke.mock.calls.at(-1)).toEqual(["open_privacy_settings"]);
});
it("never reports invalid or failed bridge data as granted",async()=>{
 bridge.invoke.mockResolvedValueOnce({microphone:"granted"});render(<CaptureDiagnostics session={session}/>);toggle();
 await screen.findByRole("alert");expect(screen.queryByLabelText("권한 조회 결과")).toBeNull();
 bridge.invoke.mockRejectedValueOnce(Error("internal data"));fireEvent.click(screen.getByRole("button",{name:"권한 다시 확인"}));await waitFor(()=>expect(screen.getByRole("alert").textContent).toContain("다시 확인"));expect(screen.queryByText("internal data")).toBeNull();
});
it("updates live input problems and pause without another permission request",async()=>{
 bridge.invoke.mockResolvedValue(granted);const view=render(<CaptureDiagnostics session={{...session,phase:"live",micStatus:"permission.denied.microphone"}}/>);toggle();await screen.findByLabelText("권한 조회 결과");
 expect(screen.getByText("권한 필요 · 시스템 설정에서 허용")).toBeTruthy();expect(screen.getByText("캡처 켜짐")).toBeTruthy();
 view.rerender(<CaptureDiagnostics session={{...session,phase:"live",micStatus:"internal.future:opaque",systemStatus:"device.changed:system"}}/>);expect(screen.queryByText("internal.future:opaque")).toBeNull();expect(screen.getByText("미확인")).toBeTruthy();expect(screen.getByText("장치 변경 · 다시 연결 중")).toBeTruthy();
 view.rerender(<CaptureDiagnostics session={{...session,phase:"paused",paused:true}}/>);expect(screen.queryByText("캡처 켜짐")).toBeNull();expect(screen.getAllByText("일시 정지")).toHaveLength(3);expect(bridge.invoke).toHaveBeenCalledTimes(1);
});
