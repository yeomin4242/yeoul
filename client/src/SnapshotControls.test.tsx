import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const bridge = vi.hoisted(() => ({ invoke: vi.fn(), listen: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: bridge.invoke }));
vi.mock("@tauri-apps/api/event", () => ({ listen: bridge.listen }));
import { ScreenCaptureState, SnapshotControls } from "./SnapshotControls";
const state: ScreenCaptureState = { enabled: false, mode: "auto", state: "idle", message: "", savedCount: 0, droppedCount: 0 };
let event: (value: { payload: ScreenCaptureState }) => void;
let stop: ReturnType<typeof vi.fn>;
beforeEach(() => {
  bridge.invoke.mockReset(); bridge.listen.mockReset(); stop = vi.fn();
  bridge.invoke.mockResolvedValue(state);
  bridge.listen.mockImplementation((_name, handler) => { event = handler; return Promise.resolve(stop); });
});
afterEach(cleanup);
describe("shared screen controls", () => {
  it("only reads state on mount, subscribes and cleans the listener", async () => {
    const view = render(<SnapshotControls saveTranscript active={false} />);
    await act(async () => {});
    expect(bridge.invoke.mock.calls.map(([name]) => name)).toEqual(["screen_capture_state"]);
    expect(bridge.listen).toHaveBeenCalledWith("screen-capture-state", expect.any(Function));
    act(() => event({ payload: { ...state, enabled: true, savedCount: 4, droppedCount: 1, message: "공유 창 기다리는 중" } }));
    expect(screen.getByText("화면 전송 실패 1회")).toBeTruthy();
    expect(screen.getByRole("button", {name:"저장된 화면 4장"})).toBeTruthy();
    expect(screen.queryByText("공유 창 기다리는 중")).toBeNull();
    view.unmount(); expect(stop).toHaveBeenCalledOnce();
  });
  it("blocks opting in when transcript retention is off but allows opting out", async () => {
    const view = render(<SnapshotControls saveTranscript={false} active={false} />);
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    expect((screen.getByRole("checkbox") as HTMLInputElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox"));
    expect(bridge.invoke).not.toHaveBeenCalledWith("screen_capture_configure", expect.anything());
    act(() => event({ payload: { ...state, enabled: true } }));
    expect((screen.getByRole("checkbox") as HTMLInputElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("checkbox"));
    await act(async () => {});
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_configure", { enabled: false });
    view.unmount();
  });
  it("requests permission and picker only through explicit buttons, and explains selected scope", async () => {
    bridge.invoke.mockImplementation((name) => Promise.resolve(name === "screen_capture_configure" ? { ...state, enabled: true, mode: "selected" } : { ...state, enabled: true }));
    render(<SnapshotControls saveTranscript active />);
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    fireEvent.click(screen.getByRole("button", { name: "선택한 창" }));
    await screen.findByText(/공유 여부와 관계없이/);
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_configure", { mode: "selected" });
    fireEvent.click(screen.getByRole("button", { name: "공유 창 직접 선택" })); await act(async () => {});
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_pick_window", undefined);
    fireEvent.click(screen.getByRole("button", { name: "캡처 권한 허용" })); await act(async () => {});
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_permissions", undefined);
  });
  it("ignores a late initial read after a newer capture event", async () => {
    let resolve!: (value: ScreenCaptureState) => void;
    bridge.invoke.mockReturnValue(new Promise((yes) => { resolve = yes; }));
    render(<SnapshotControls saveTranscript active />);
    act(() => event({ payload: { ...state, enabled: true, savedCount: 7 } }));
    await act(async () => resolve(state));
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("button",{name:"기록 설정 닫기"}));
    expect(screen.getByRole("button", {name:"저장된 화면 7장"})).toBeTruthy();
  });
  it("configures combined capture and picks my shared window without disabling incoming detection", async () => {
    bridge.invoke.mockImplementation((name, args) => Promise.resolve(name === "screen_capture_configure" || name === "screen_capture_pick_window" ? { ...state, enabled: true, mode: args?.mode ?? "both", message: "상대 공유 화면 감지 중" } : { ...state, enabled: true }));
    render(<SnapshotControls saveTranscript active />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    expect(screen.getByRole("button", { name: "상대 공유" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByRole("button", { name: "공유 창 직접 선택" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "상대 + 내 창" }));
    await screen.findByRole("button", { name: "내 공유 창 선택" });
    fireEvent.click(screen.getByRole("button", { name: "기록 안내" }));
    expect(screen.getByText(/내 창을 고르지 않아도 상대 공유 화면 감지는 계속/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "도움말 닫기" }));
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_configure", { mode: "both" });
    expect(screen.getByText(/선택한 창은 공유 여부와 관계없이/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "내 공유 창 선택" })); await act(async () => {});
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_pick_window", { combined: true });
    expect(screen.getByRole("button", { name: "상대 + 내 창" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByText("상대 공유 화면 감지 중")).toBeNull();
  });
  it("hides capture sub-options while capture is off and never opts in when showing the default", async () => {
    bridge.invoke.mockResolvedValue({ ...state, mode: "both" });
    render(<SnapshotControls saveTranscript active={false} />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    expect(screen.queryByRole("group", { name: "화면 캡처 대상" })).toBeNull();
    expect(screen.queryByRole("button", { name: "내 공유 창 선택" })).toBeNull();
    expect(bridge.invoke.mock.calls.map(([name]) => name)).toEqual(["screen_capture_state"]);
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
  });
  it("preserves combined detection and displays picker errors without changing capture mode", async () => {
    bridge.invoke.mockImplementation((name) => name === "screen_capture_pick_window" ? Promise.reject(new Error("창 선택을 취소했습니다.")) : Promise.resolve({ ...state, enabled: true, mode: "both", message: "상대 공유 창 기다리는 중" }));
    render(<SnapshotControls saveTranscript active />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    fireEvent.click(screen.getByRole("button", { name: "내 공유 창 선택" }));
    await screen.findByRole("alert");
    expect(screen.getByRole("alert").textContent).toBe("창 선택을 취소했습니다.");
    expect(screen.queryByText("상대 공유 창 기다리는 중")).toBeNull();
    expect(screen.getByRole("button", { name: "상대 + 내 창" }).getAttribute("aria-pressed")).toBe("true");
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
  });

});

describe("persisted preview and meeting scope", () => {
  it("renders only an acknowledged current preview and rejects an older meeting response", async () => {
    let resolve!: (value: unknown) => void;
    const current = { ...state, enabled: true, meetingId: "old", previewRevision: 1, savedCount: 1 };
    bridge.invoke.mockImplementation((name) => name === "screen_capture_preview" ? new Promise((yes) => { resolve = yes; }) : Promise.resolve(current));
    render(<SnapshotControls saveTranscript active />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "저장된 화면 1장" }));
    const oldResolve = resolve;
    act(() => event({ payload: { ...current, meetingId: "new", previewRevision: 2, savedCount: 0 } }));
    await act(async () => oldResolve({ meetingId: "old", revision: 1, thumbnails: [{ id: "S1", thumbnailBase64: "old-image" }] }));
    expect(screen.queryByAltText("저장된 화면 S1")).toBeNull();
    await act(async () => resolve({ meetingId: "new", revision: 2, thumbnails: [{ id: "S2", thumbnailBase64: "stored-image" }] }));
    expect((screen.getByAltText("저장된 화면 S2") as HTMLImageElement).src).toBe("data:image/jpeg;base64,stored-image");
  });
  it("turns capture off for the meeting through its runtime command without changing the global preference", async () => {
    const current = { ...state, enabled: true, meetingId: "meeting", previewRevision: 1 };
    bridge.invoke.mockImplementation((name) => Promise.resolve(name === "screen_capture_preview" ? { meetingId: "meeting", revision: 1, thumbnails: [] } : current));
    render(<SnapshotControls saveTranscript active />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    fireEvent.click(screen.getByRole("button", { name: "이번 회의만 캡처 끄기" })); await act(async () => {});
    expect(bridge.invoke).toHaveBeenCalledWith("screen_capture_meeting_off", { suppressed: true });
    expect(bridge.invoke).not.toHaveBeenCalledWith("screen_capture_configure", expect.anything());
  });
});

describe("capture notice, focus and actionable errors", () => {
  it.each(["selected", "both"] as const)("explains own-window scope in %s settings without repeating it on the reading view", async (mode) => {
    bridge.invoke.mockResolvedValue({ ...state, enabled: true, mode });
    render(<SnapshotControls saveTranscript active />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    expect(screen.getByText(/선택한 창은 공유 여부와 관계없이/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "기록 설정 닫기" }));
    expect(screen.queryByText(/선택한 창은 공유 여부와 관계없이/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    expect(screen.getByText(/선택한 창은 공유 여부와 관계없이/)).toBeTruthy();
  });
  it.each(["settings", "preview"])("restores the %s opener after close button and Escape", async (panel) => {
    render(<SnapshotControls saveTranscript active />); await act(async () => {});
    if(panel === "preview") act(() => event({payload:{...state,savedCount:1}}));
    const opener = screen.getByRole("button", { name: panel === "settings" ? "기록 설정" : "저장된 화면 1장" });
    const closeName = panel === "settings" ? "기록 설정 닫기" : "미리보기 닫기";
    fireEvent.click(opener);
    let close = screen.getByRole("button", { name: closeName }); close.focus(); fireEvent.click(close);
    expect(document.activeElement).toBe(opener);
    fireEvent.click(opener);
    close = screen.getByRole("button", { name: closeName }); close.focus(); fireEvent.keyDown(close, { key: "Escape" });
    expect(document.activeElement).toBe(opener);
    expect(screen.queryByRole("button", { name: closeName })).toBeNull();
  });
  it("propagates command errors and recovery without changing the native status", async () => {
    const visibility = vi.fn();
    bridge.invoke.mockImplementation((name) => name === "screen_capture_pick_window" ? Promise.reject("창 선택 실패") : Promise.resolve({ ...state, enabled: true, mode: "selected" }));
    render(<SnapshotControls saveTranscript active onErrorVisibilityChange={visibility} />); await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "기록 설정" }));
    fireEvent.click(screen.getByRole("button", { name: "공유 창 직접 선택" })); await act(async () => {});
    expect(visibility).toHaveBeenLastCalledWith(true);
    fireEvent.click(screen.getByRole("button", { name: "캡처 권한 허용" })); await act(async () => {});
    expect(visibility).toHaveBeenLastCalledWith(false);
  });
  it("propagates subscription failure and clears parent visibility on unmount", async () => {
    const visibility = vi.fn(); bridge.listen.mockRejectedValue("subscription failure");
    const view = render(<SnapshotControls saveTranscript active onErrorVisibilityChange={visibility} />); await act(async () => {});
    expect(screen.getByRole("alert").textContent).toContain("구독하지 못했습니다");
    expect(visibility).toHaveBeenLastCalledWith(true);
    view.unmount(); expect(visibility).toHaveBeenLastCalledWith(false);
  });
  it("propagates preview failure and recovers after a current preview arrives", async () => {
    const visibility = vi.fn(), current = { ...state, enabled: true, meetingId: "m", previewRevision: 1 };
    let failing = true;
    bridge.invoke.mockImplementation((name) => name === "screen_capture_preview" ? failing ? Promise.reject("preview failed") : Promise.resolve({ meetingId: "m", revision: 2, thumbnails: [] }) : Promise.resolve(current));
    render(<SnapshotControls saveTranscript active onErrorVisibilityChange={visibility} />); await act(async () => {});
    expect(visibility).toHaveBeenLastCalledWith(true);
    expect(screen.getByRole("alert").textContent).toContain("미리보기");
    failing = false;
    act(() => event({ payload: { ...current, previewRevision: 2 } })); await act(async () => {});
    expect(visibility).toHaveBeenLastCalledWith(false);
  });
});

it("traps recording dialog focus, blocks covered controls, and restores the opener", async () => {
  const { container } = render(<SnapshotControls saveTranscript active />); await act(async () => {});
  const opener = screen.getByRole("button", { name: "기록 설정" }); fireEvent.click(opener);
  const modal = screen.getByRole("dialog", { name: "기록 설정" });
  const first = screen.getByRole("button", { name: "기록 설정 닫기" });
  const last = screen.getByLabelText("기록 안내");
  expect(document.activeElement).toBe(first);
  expect(container.inert).toBe(true);
  expect(modal.parentElement).toBe(document.body);
  expect(modal.closest("[inert]")).toBeNull();
  last.focus(); fireEvent.keyDown(last, { key: "Tab" }); expect(document.activeElement).toBe(first);
  fireEvent.keyDown(first, { key: "Tab", shiftKey: true }); expect(document.activeElement).toBe(last);
  fireEvent.keyDown(last, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull(); expect(document.activeElement).toBe(opener);
  expect(container.inert).toBe(false);
});

it("keeps normal waiting and empty capture counts out of the reading view while retaining settings descriptions",async()=>{
 render(<SnapshotControls saveTranscript={false} active={false}/>);await act(async()=>{});
 expect(screen.queryByRole("button",{name:"저장된 화면 0장"})).toBeNull();
 const settings=screen.getByRole("button",{name:"기록 설정"});
 expect(settings.getAttribute("aria-describedby")).toBe("recording-state");
 expect(document.getElementById("recording-state")?.textContent).toContain("전사 저장 안 함");
 expect(screen.queryByText("음성·화면·회의록을 저장하려면 전사 저장을 켜세요.")).toBeNull();
 fireEvent.click(settings);
 expect(screen.getByText("음성·화면·회의록을 저장하려면 전사 저장을 켜세요.")).toBeTruthy();
});
it("closes the native recording settings dialog when clicking outside its bounds",async()=>{
 render(<SnapshotControls saveTranscript={false} active={false}/>);await act(async()=>{});
 fireEvent.click(screen.getByRole("button",{name:"기록 설정"}));
 const dialog=screen.getByRole("dialog",{name:"기록 설정"}) as HTMLDialogElement;
 vi.spyOn(dialog,"getBoundingClientRect").mockReturnValue({left:100,top:100,right:400,bottom:300,width:300,height:200,x:100,y:100,toJSON:()=>({})});
 fireEvent.click(dialog,{clientX:200,clientY:200});
 expect(screen.getByRole("dialog",{name:"기록 설정"})).toBe(dialog);
 fireEvent.click(dialog,{clientX:10,clientY:10});
 expect(screen.queryByRole("dialog",{name:"기록 설정"})).toBeNull();
});
