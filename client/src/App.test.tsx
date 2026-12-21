import React from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const bridge = vi.hoisted(() => ({
  listeners: new Map<string, (event: { payload: unknown }) => void>(),
  invoke: vi.fn(),
  setAlwaysOnTop: vi.fn(),
  startDragging: vi.fn(),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: bridge.invoke }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(
    (name: string, callback: (event: { payload: unknown }) => void) => {
      bridge.listeners.set(name, callback);
      return Promise.resolve(() => bridge.listeners.delete(name));
    },
  ),
}));
vi.mock("@tauri-apps/api/window", () => ({
  getCurrentWindow: () => ({
    setAlwaysOnTop: bridge.setAlwaysOnTop,
    startDragging: bridge.startDragging,
    minimize: vi.fn(),
    close: vi.fn(),
  }),
}));
import { App } from "./main";
function openRecordingSettings(){
 fireEvent.click(screen.getByRole('button',{name:'설정'}));
 fireEvent.click(screen.getByRole('tab',{name:'기록'}));
}

let resize: ResizeObserverCallback;
class Observer {
  constructor(private callback: ResizeObserverCallback) {}
  observe(target:Element) { if(target.classList.contains("reader")) resize=this.callback; }
  disconnect() {}
  unobserve() {}
}
const settings = {
  personalContext:{enabled:false,name:"",role:"",company:"",focus:""},
  endpoint: "ws://127.0.0.1:8765/ws",
  languages: ["ko", "en"],
  translationLanguage: 'ko',
  fallbackLanguage: 'en',
  micLanguage: "ko",
  systemLanguage: "en",
  micEnabled: true,
  systemEnabled: true,
  autoNotes: false,
  autoNotesLanguage: "ko",
  contextEnabled:false,
  meetingTopic:"",
  referenceDocuments:[],
};
const idle = {
  phase: "idle",
  message: "대기",
  sessionId: null,
  micStatus: "대기",
  systemStatus: "대기",
  micLevel: 0,
  systemLevel: 0,
  paused: false,
  micEnabled: true,
  systemEnabled: true,
};
function emit(name: string, payload: unknown) {
  act(() => bridge.listeners.get(name)?.({ payload }));
}
function caption(
  utterance: string,
  seq: number,
  text: string,
  position: number,
) {
  emit("server-event", {
    type: "source.partial",
    session_id: "a",
    event_seq: seq,
    source: "mic",
    utterance_id: utterance,
    source_revision: 1,
    translation_revision: 1,
    start_sample: position,
    text,
  });
}
beforeEach(() => {
  bridge.listeners.clear();
  bridge.invoke.mockReset();
  bridge.setAlwaysOnTop.mockReset();
  bridge.startDragging.mockReset();
  bridge.startDragging.mockResolvedValue(undefined);
  bridge.setAlwaysOnTop.mockResolvedValue(undefined);
  bridge.invoke.mockImplementation((command: string) =>
    Promise.resolve(
      command === "load_settings"
        ? { settings, hasToken: true, snapshot: idle }
        : command === "load_window_placement" ? { anchor: "right", configured: true } : undefined,
    ),
  );
  vi.stubGlobal("ResizeObserver", Observer);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it("updates both audio meters without changing session controls and clears them while paused", async () => {
  render(<App/>);
  await waitFor(() => expect(bridge.listeners.has("client-meter")).toBe(true));
  emit("client-state", {...idle, phase: "live"});
  const mic = screen.getByRole("button", {name: "마이크 전환"});
  const system = screen.getByRole("button", {name: "시스템 오디오 전환"});
  const width = (button: HTMLElement) => button.querySelector<HTMLElement>(".level > i")?.style.width;
  emit("client-meter", {micLevel: 0.05, systemLevel: 0.08});
  expect(width(mic)).toBe("40%");
  expect(width(system)).toBe("64%");
  expect(mic.getAttribute("aria-pressed")).toBe("true");
  emit("client-state", {...idle, phase: "paused", paused: true});
  emit("client-meter", {micLevel: 0.1, systemLevel: 0.1});
  expect(width(mic)).toBe("0%");
  expect(width(system)).toBe("0%");
  emit("client-state", {...idle, phase: "live"});
  expect(width(mic)).toBe("0%");
});
describe("production settings dialog", () => {
  it("keeps diagnostics collapsed and reads permissions without saving or starting capture", async () => {
    render(<App/>);
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    fireEvent.click(screen.getByRole("button",{name:"설정"}));
    expect(bridge.invoke.mock.calls.some(([name])=>name==="capture_permissions")).toBe(false);
    bridge.invoke.mockResolvedValueOnce({microphone:"denied",screenRecording:false,accessibility:true});
    const details=screen.getByText("연결·권한 확인").closest("details")!;
    details.open=true;fireEvent(details,new Event("toggle"));
    await screen.findByText("허용 필요");
    expect(bridge.invoke).toHaveBeenCalledWith("capture_permissions");
    expect(bridge.invoke.mock.calls.some(([name])=>["save_settings","start_meeting","meeting_control","screen_capture_permissions"].includes(name))).toBe(false);
    fireEvent.keyDown(document.activeElement!,{key:"Escape"});
    expect(screen.queryByRole("dialog")).toBeNull();
  });
  it("keeps icon-only input choices named, exposes selection, and saves only on request", async () => {
    render(<App/>);
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    fireEvent.click(screen.getByRole("button",{name:"설정"}));
    const mic=screen.getByRole("button",{name:"마이크 입력 사용"});
    const system=screen.getByRole("button",{name:"시스템 오디오 입력 사용"});
    expect(mic.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(mic);
    expect(mic.getAttribute("aria-pressed")).toBe("false");
    expect(system.getAttribute("aria-pressed")).toBe("true");
    expect(bridge.invoke.mock.calls.some(([name])=>name==="save_settings"||name==="meeting_control")).toBe(false);
    fireEvent.click(screen.getByRole("button",{name:"설정 저장"}));
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("save_settings",{settings:{...settings,micEnabled:false,saveTranscript:true},token:null}));
  });

  it("focuses the dialog, traps Tab, blocks background focus, closes with Escape and restores the opener", async () => {
    const { container } = render(<App />);
    await waitFor(() =>
      expect(bridge.invoke).toHaveBeenCalledWith("load_settings"),
    );
    const opener = screen.getByRole("button", { name: "설정" });
    opener.focus();
    fireEvent.click(opener);
    const modal = screen.getByRole("dialog"),
      address = screen.getByLabelText("서버 주소"),
      close = screen.getByRole("button", { name: "설정 닫기" }),
      save = screen.getByRole("button", { name: "설정 저장" });
    expect(document.activeElement).toBe(close);
    expect(address.closest("details")?.open).toBe(false);
    fireEvent.click(screen.getByText("서버 연결",{selector:"summary"}));
    address.focus();
    expect(document.activeElement).toBe(address);
    expect(
      (container.querySelector(".meeting-surface") as HTMLElement).inert,
    ).toBe(true);
    save.focus();
    fireEvent.keyDown(save, { key: "Tab" });
    expect(document.activeElement).toBe(close);
    fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(save);
    opener.focus();
    expect(modal.contains(document.activeElement)).toBe(true);
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener);
    expect(
      (container.querySelector(".meeting-surface") as HTMLElement).inert,
    ).toBe(false);
    expect(
      bridge.invoke.mock.calls.filter((c) => c[0] === "meeting_control"),
    ).toHaveLength(0);
  });
  it("restores the settings trigger after a pointer click that does not natively focus buttons", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    const opener = screen.getByRole("button", { name: "설정" });
    expect(document.activeElement).not.toBe(opener);
    fireEvent.click(opener);
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener);
  });
  it("sends only the source flag being changed even before snapshots catch up", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalled());
    emit("client-state", { ...idle, phase: "live" });
    fireEvent.click(screen.getByRole("button", { name: "마이크 전환" }));
    fireEvent.click(screen.getByRole("button", { name: "시스템 오디오 전환" }));
    expect(bridge.invoke).toHaveBeenCalledWith("meeting_control", {
      action: "sources",
      mic: false,
      system: undefined,
    });
    expect(bridge.invoke).toHaveBeenCalledWith("meeting_control", {
      action: "sources",
      mic: undefined,
      system: false,
    });
  });
});
describe("whole translation with speaker spans",()=>{
 it("shows speaker source spans and a single shared translation",async()=>{
  const {container}=render(<App/>);await waitFor(()=>expect(bridge.listeners.has("server-event")).toBe(true));
  emit("client-state",{...idle,phase:"live"});emit("server-event",{type:"session.ready",session_id:"a",event_seq:0,annotation_scope:"meeting"});
  const parts=[{index:0,text:"먼저",translation:"",start_sample:0,end_sample:4000,speaker_id:null,speaker_status:"uncertain",status:"translation_pending",translation_scope:"caption"},{index:1,text:" 다음 발언",translation:"",start_sample:4000,end_sample:16000,speaker_id:1,speaker_status:"matched",status:"translation_pending",translation_scope:"caption"}];
  const common={session_id:"a",source:"mic",utterance_id:"u",source_revision:1,translation_revision:1,start_sample:0,end_sample:16000,text:"먼저 다음 발언",annotation_scope:"meeting"};
  emit("server-event",{...common,type:"source.final",event_seq:1,parts});
  emit("server-event",{...common,type:"caption.final",event_seq:2,parts:parts.map(p=>({...p,status:"ok"})),translation:"One complete translation",status:"ok"});
  expect(container.querySelectorAll('.caption-source-span')).toHaveLength(2);
  expect([...container.querySelectorAll('.translation')].filter(el=>el.textContent?.includes('One complete translation'))).toHaveLength(1);
  expect(screen.getByRole('img',{name:'화자 1'})).toBeTruthy();
 });
});
describe("production transcript reader", () => {
  it("does not measure old paragraphs while following text, resize, and programmatic scroll updates", async () => {
    const {container}=render(<App/>);
    await waitFor(()=>expect(bridge.listeners.has("server-event")).toBe(true));
    emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
    act(()=>{
      for(let index=0;index<128;index++)caption(`history-${index}`,index+1,`Earlier speech ${index}`,index*16000);
    });
    const reader=screen.getByRole("region",{name:"회의 자막"});
    Object.defineProperties(reader,{scrollHeight:{get:()=>20000},clientHeight:{get:()=>400}});
    const rectangles=vi.fn(()=>({top:-100,bottom:-20}) as DOMRect);
    container.querySelectorAll<HTMLElement>("[data-paragraph]").forEach(node=>{node.getBoundingClientRect=rectangles;});
    caption("latest",129,"New speech while following",128*16000);
    act(()=>resize([],{} as ResizeObserver));
    fireEvent.scroll(reader);
    expect(reader.scrollTop).toBe(20000);
    expect(screen.getByRole("button",{name:"자동 따라가기"}).getAttribute("aria-pressed")).toBe("true");
    expect(rectangles).not.toHaveBeenCalled();
  });
  it("does not restore a reading anchor for metadata-only server events", async () => {
    const {container}=render(<App/>);
    await waitFor(()=>expect(bridge.listeners.has("server-event")).toBe(true));
    emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
    caption("first",1,"Reading a paragraph",0);
    const reader=screen.getByRole("region",{name:"회의 자막"});
    reader.getBoundingClientRect=()=>({top:0,bottom:400}) as DOMRect;
    const rectangle=vi.fn(()=>({top:40,bottom:140}) as DOMRect);
    container.querySelector<HTMLElement>("[data-paragraph]")!.getBoundingClientRect=rectangle;
    fireEvent.click(screen.getByRole("button",{name:"자동 따라가기"}));
    rectangle.mockClear();
    emit("server-event",{type:"speaker.activity",session_id:"a",event_seq:2,source:"mic",stream_id:"native:mic",version:1,observed_through_sample:16000,input_through_sample:16000,active:true,provisional:false,overlap:false,speaker_id:1});
    emit("server-event",{type:"session.pong",session_id:"a",event_seq:3});
    expect(screen.getByRole("button",{name:"자동 따라가기"}).getAttribute("aria-pressed")).toBe("false");
    expect(rectangle).not.toHaveBeenCalled();
  });
  it.each(["keyboard","manual-lock","caption-focus"])("captures the reading anchor when following stops through %s",async transition=>{
    const {container}=render(<App/>);
    await waitFor(()=>expect(bridge.listeners.has("server-event")).toBe(true));
    emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
    caption("first",1,"Earlier paragraph",0);
    caption("visible",2,"Read this paragraph",16000);
    const reader=screen.getByRole("region",{name:"회의 자막"});
    Object.defineProperties(reader,{scrollHeight:{get:()=>1600},clientHeight:{get:()=>400}});
    reader.getBoundingClientRect=()=>({top:0,bottom:400}) as DOMRect;
    let growth=0;
    const articles=container.querySelectorAll<HTMLElement>("[data-paragraph]");
    articles[0].getBoundingClientRect=()=>({top:50-reader.scrollTop,bottom:150-reader.scrollTop}) as DOMRect;
    articles[1].getBoundingClientRect=()=>({top:240+growth-reader.scrollTop,bottom:340+growth-reader.scrollTop}) as DOMRect;
    reader.scrollTop=200;
    if(transition==="keyboard"){
      fireEvent.keyDown(reader,{key:"PageUp"});fireEvent.scroll(reader);
    }else if(transition==="manual-lock")fireEvent.click(screen.getByRole("button",{name:"자동 따라가기"}));
    else act(()=>articles[1].querySelector<HTMLButtonElement>(".caption-tools-toggle")!.focus());
    expect(screen.getByRole("button",{name:"자동 따라가기"}).getAttribute("aria-pressed")).toBe("false");
    growth=140;
    emit("server-event",{type:"translation.delta",session_id:"a",event_seq:3,source:"mic",utterance_id:"first",source_revision:1,translation_revision:1,text:"Late translation above the reading position"});
    expect(reader.scrollTop).toBe(340);
    expect(articles[1].getBoundingClientRect().top).toBe(40);
    growth=220;act(()=>resize([],{} as ResizeObserver));
    expect(reader.scrollTop).toBe(420);
    expect(articles[1].getBoundingClientRect().top).toBe(40);
    fireEvent.click(screen.getByRole("button",{name:"최신 자막으로"}));
    expect(reader.scrollTop).toBe(1600);
    expect(document.activeElement).toBe(reader);
  });
  it("keeps following through text enlargement instead of treating the shortcut as a manual scroll", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.listeners.has("server-event")).toBe(true));
    emit("server-event", { type: "session.ready", session_id: "a", event_seq: 0 });
    caption("first", 1, "Spoken paragraph", 0);
    const reader = screen.getByRole("region", { name: "회의 자막" });
    Object.defineProperties(reader, {
      scrollHeight: { get: () => 1200 },
      clientHeight: { get: () => 400 },
    });
    reader.scrollTop = 400;
    fireEvent.keyDown(reader, { key: "=", metaKey: true });
    fireEvent.scroll(reader);
    expect(screen.getByRole("button", { name: "자동 따라가기" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByRole("button", { name: "최신 자막으로" })).toBeNull();
    act(() => resize([], {} as ResizeObserver));
    expect(reader.scrollTop).toBe(1200);
  });
  it("lets keyboard users freeze automatic scrolling without pausing audio, even at the bottom", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.listeners.has("server-event")).toBe(true));
    emit("client-state", { ...idle, phase: "live" });
    emit("server-event", { type: "session.ready", session_id: "a", event_seq: 0 });
    caption("first", 1, "First spoken paragraph", 0);
    const reader = screen.getByRole("region", { name: "회의 자막" });
    const toggle = screen.getByRole("button", { name: "자동 따라가기" });
    let height = 800;
    Object.defineProperties(reader, {
      scrollHeight: { get: () => height },
      clientHeight: { get: () => 400 },
    });
    reader.scrollTop = 400;
    act(() => toggle.focus());
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    fireEvent.keyDown(reader, { key: "End" });
    fireEvent.scroll(reader);
    height = 1200;
    caption("second", 2, "Speech continues while reading is fixed", 16000);
    expect(reader.scrollTop).toBe(400);
    expect(document.activeElement).toBe(toggle);
    expect(bridge.invoke.mock.calls.some(([command]) => command === "meeting_control")).toBe(false);
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(document.activeElement).toBe(reader);
    height = 1600;
    caption("third", 3, "Following resumes", 32000);
    expect(reader.scrollTop).toBe(1600);
  });
  it("announces search results and returns keyboard focus when search closes", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalled());
    emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
    caption("searchable",1,"Searchable meeting speech",0);
    const toggle = screen.getByRole("button", { name: "자막 검색" });
    fireEvent.click(toggle);
    const input = screen.getByRole("textbox", { name: "이 창의 자막 검색" });
    expect(document.activeElement).toBe(input);
    fireEvent.change(input, { target: { value: "absent" } });
    expect(screen.getByRole("status", { name: "검색 결과 0개" })).toBeTruthy();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("search")).toBeNull();
    expect(document.activeElement).toBe(toggle);
    fireEvent.click(toggle);
    fireEvent.click(screen.getByRole("button", { name: "검색 닫기" }));
    expect(document.activeElement).toBe(toggle);
  });
  it("keeps onboarding at its beginning when a compact empty window resizes", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalled());
    const reader = screen.getByLabelText("회의 자막");
    Object.defineProperties(reader, {
      scrollHeight: { get: () => 800 },
      clientHeight: { get: () => 200 },
    });
    act(() => resize([], {} as ResizeObserver));
    expect(reader.scrollTop).toBe(0);
    emit("client-gap", { reason: "입력 대기", interrupted: false });
    expect(reader.scrollTop).toBe(0);
  });
  it("anchors a scrolled paragraph through late translation and resize, then jumps to latest", async () => {
    const { container } = render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalled());
    emit("server-event", {
      type: "session.ready",
      session_id: "a",
      event_seq: 0,
    });
    caption("first", 1, "earlier", 0);
    caption("visible", 2, "reading here", 16000);
    const reader = screen.getByLabelText("회의 자막");
    Object.defineProperties(reader, {
      scrollHeight: { get: () => 1600 },
      clientHeight: { get: () => 400 },
    });
    let growth = 0;
    reader.getBoundingClientRect = () => ({ top: 0, bottom: 400 }) as DOMRect;
    const articles = container.querySelectorAll<HTMLElement>("article");
    articles[0].getBoundingClientRect = () =>
      ({
        top: 50 - reader.scrollTop,
        bottom: 150 - reader.scrollTop,
      }) as DOMRect;
    articles[1].getBoundingClientRect = () =>
      ({
        top: 240 + growth - reader.scrollTop,
        bottom: 340 + growth - reader.scrollTop,
      }) as DOMRect;
    fireEvent.wheel(reader, { deltaY: -200 });
    reader.scrollTop = 200;
    fireEvent.scroll(reader);
    expect(screen.getByRole("button", { name: "최신 자막으로" })).toBeTruthy();
    growth = 140;
    emit("server-event", {
      type: "translation.delta",
      session_id: "a",
      event_seq: 3,
      source: "mic",
      utterance_id: "first",
      source_revision: 1,
      translation_revision: 1,
      text: "뒤늦게 도착해 여러 줄로 길어지는 번역",
    });
    expect(reader.scrollTop).toBe(340);
    expect(articles[1].getBoundingClientRect().top).toBe(40);
    growth = 220;
    act(() => resize([], {} as ResizeObserver));
    expect(reader.scrollTop).toBe(420);
    expect(articles[1].getBoundingClientRect().top).toBe(40);
    fireEvent.click(screen.getByRole("button", { name: "최신 자막으로" }));
    expect(reader.scrollTop).toBe(1600);
    expect(document.activeElement).toBe(reader);
    expect(screen.queryByRole("button", { name: "최신 자막으로" })).toBeNull();
  });
  it("keeps a reading position with 200 captions during a late translation at 200% text scale", async () => {
    const {container}=render(<App/>);
    await waitFor(()=>expect(bridge.listeners.has("server-event")).toBe(true));
    emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
    act(()=>{
      for(let i=0;i<200;i++)bridge.listeners.get("server-event")?.({payload:{
        type:"source.partial",session_id:"a",event_seq:i+1,source:"mic",utterance_id:`long-${i}`,
        source_revision:1,translation_revision:1,start_sample:i*16000,text:`발화 ${i}`,
        speaker_id:i%3+1,speaker_status:"matched",
      }});
    });
    const reader=screen.getByRole("region",{name:"회의 자막"});
    const articles=container.querySelectorAll<HTMLElement>("[data-paragraph]");
    expect(articles).toHaveLength(200);
    Object.defineProperties(reader,{scrollHeight:{get:()=>20000},clientHeight:{get:()=>400}});
    reader.getBoundingClientRect=()=>({top:0,bottom:400}) as DOMRect;
    let growth=0;
    articles[0].getBoundingClientRect=()=>({top:50-reader.scrollTop,bottom:150-reader.scrollTop}) as DOMRect;
    articles[1].getBoundingClientRect=()=>({top:240+growth-reader.scrollTop,bottom:340+growth-reader.scrollTop}) as DOMRect;
    const oldScale=localStorage.getItem("yeoul-text-scale");
    try {
      for(let i=0;i<4;i++)fireEvent.keyDown(document,{key:"+",metaKey:true});
      expect(document.documentElement.style.fontSize).toBe("32px");
      expect(container.querySelector(".large-text")).not.toBeNull();
      fireEvent.wheel(reader,{deltaY:-200});reader.scrollTop=200;fireEvent.scroll(reader);
      growth=140;
      emit("server-event",{type:"translation.delta",session_id:"a",event_seq:201,source:"mic",utterance_id:"long-0",source_revision:1,translation_revision:1,text:"A longer translation above the reading position."});
      expect(reader.scrollTop).toBe(340);
      expect(articles[1].getBoundingClientRect().top).toBe(40);
      expect(container.querySelectorAll("[data-paragraph]")).toHaveLength(200);
      fireEvent.click(screen.getByRole("button",{name:"최신 자막으로"}));
      expect(reader.scrollTop).toBe(20000);
    } finally {
      fireEvent.keyDown(document,{key:"0",metaKey:true});
      if(oldScale===null)localStorage.removeItem("yeoul-text-scale");else localStorage.setItem("yeoul-text-scale",oldScale);
    }
  });
  it("keeps a focused caption action in place when new speech arrives until latest is requested", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.listeners.has("server-event")).toBe(true));
    emit("server-event", { type: "session.ready", session_id: "a", event_seq: 0 });
    caption("first", 1, "reading with keyboard", 0);
    fireEvent.click(screen.getByRole("button", { name: "화자 필터" }));
    const filter = screen.getByLabelText("화자");
    const reader = screen.getByRole("region", { name: "회의 자막" });
    let height = 800;
    Object.defineProperties(reader, {
      scrollHeight: { get: () => height },
      clientHeight: { get: () => 400 },
    });
    reader.scrollTop = 400;
    fireEvent.click(screen.getByRole("button", { name: "00:00 자막 도구" }));
    const copy = screen.getByRole("button", { name: "자막 복사" });
    act(() => copy.focus());
    height = 1200;
    caption("next", 2, "new speech", 16000);
    expect(screen.getByLabelText("화자")).toBe(filter);
    expect(reader.scrollTop).toBe(400);
    expect(document.activeElement).toBe(copy);
    fireEvent.keyDown(copy, { key: "Tab" });
    reader.scrollTop = 800;
    fireEvent.scroll(reader);
    height = 1600;
    caption("third", 3, "more speech", 32000);
    expect(reader.scrollTop).toBe(800);
    fireEvent.click(screen.getByRole("button", { name: "최신 자막으로" }));
    expect(document.activeElement).toBe(reader);
    height = 2000;
    caption("fourth", 4, "following again", 48000);
    expect(reader.scrollTop).toBe(2000);
  });
  it("places an old-session interruption before a new-session caption in the mounted reader", async () => {
    const { container } = render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalled());
    emit("server-event", {
      type: "session.ready",
      session_id: "a",
      event_seq: 0,
    });
    caption("first", 1, "old", 0);
    emit("client-gap", { reason: "connection lost", interrupted: true });
    emit("server-event", {
      type: "session.ready",
      session_id: "b",
      event_seq: 0,
    });
    emit("server-event", {
      type: "source.partial",
      session_id: "b",
      event_seq: 1,
      source: "mic",
      utterance_id: "next",
      source_revision: 1,
      translation_revision: 1,
      text: "new",
      start_sample: 0,
    });
    expect(
      Array.from(container.querySelectorAll("article,[data-notice]")).map(
        (e) =>
          e.matches("article")
            ? e.querySelector(".source-text")!.textContent
            : e.textContent,
      ),
    ).toEqual(["old", "··· connection lost", "new"]);
  });
});

describe("meeting archive integration", () => {
  it("locks the outer scroller at zero while the library is open and restores it on close",async()=>{
    const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    const frame=container.querySelector<HTMLElement>(".window")!;frame.scrollTop=194;
    fireEvent.click(screen.getByRole("button",{name:"회의록 보관함"}));
    expect(frame.classList.contains("has-library")).toBe(true);expect(frame.scrollTop).toBe(0);
    fireEvent.click(screen.getByRole("button",{name:"회의록 닫기"}));expect(frame.classList.contains("has-library")).toBe(false);expect(frame.scrollTop).toBe(194);
  });
  it("shows the saving choice before start, persists opt-out, and locks it while capturing", async () => {
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    openRecordingSettings();
    const preference = screen.getByRole("checkbox", { name: "전사 저장" }) as HTMLInputElement;
    expect(preference.checked).toBe(true);
    fireEvent.click(preference);
    await waitFor(()=>expect(preference.disabled).toBe(false));
    fireEvent.click(screen.getByRole("button",{name:"설정 닫기"}));
    fireEvent.click(screen.getByRole("button", { name: "자막 시작" }));
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("start_meeting"));
    expect(bridge.invoke).toHaveBeenCalledWith("save_settings", {
      settings: { ...settings, saveTranscript: false }, token: null,
    });
    emit("client-state", { ...idle, phase: "live" });
    openRecordingSettings();
    expect((screen.getByRole("checkbox",{name:"전사 저장"}) as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByText("저장 안 함 · 이 창에서만 읽기")).toBeTruthy();
  });
});

describe("automatic note preferences",()=>{
  it("requires transcript saving, remembers the opt-in and language, and locks the meeting choice",async()=>{
    render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    openRecordingSettings();
    const option=screen.getByRole("checkbox",{name:"자동 정리"}) as HTMLInputElement;
    expect(option.checked).toBe(false);fireEvent.click(option);
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("save_settings",{settings:{...settings,saveTranscript:true,autoNotes:true},token:null}));
    await waitFor(()=>expect((screen.getByRole("combobox",{name:"자동 정리 언어"}) as HTMLSelectElement).disabled).toBe(false));
    fireEvent.change(screen.getByRole("combobox",{name:"자동 정리 언어"}),{target:{value:"en"}});
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("save_settings",{settings:{...settings,saveTranscript:true,autoNotes:true,autoNotesLanguage:"en"},token:null}));
    emit("client-state",{...idle,phase:"live"});expect(option.disabled).toBe(true);
  });
  it("rolls back a failed opt-in without claiming that it was remembered",async()=>{
    bridge.invoke.mockImplementation(command=>command==="load_settings"?Promise.resolve({settings,hasToken:true,snapshot:idle}):command==="load_window_placement"?Promise.resolve({anchor:"right",configured:true}):command==="save_settings"?Promise.reject("disk full"):Promise.resolve(undefined));
    render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));openRecordingSettings();
    fireEvent.click(screen.getByRole("checkbox",{name:"자동 정리"}));await waitFor(()=>expect(screen.getByRole("alert").textContent).toContain("자동 정리 설정을 기억하지 못했습니다"));
    expect((screen.getByRole("checkbox",{name:"자동 정리"}) as HTMLInputElement).checked).toBe(false);
  });
});
describe("window placement", () => {
  it("renders the first-run right choice before revealing the window", async () => {
    let chooserWasVisible = false;
    bridge.invoke.mockImplementation((command: string, args?: { anchor?: string }) => {
      if (command === "load_settings") return Promise.resolve({ settings, hasToken: true, snapshot: idle });
      if (command === "load_window_placement") return Promise.resolve({ anchor: "right", configured: false });
      if (command === "show_main_window") chooserWasVisible = Boolean(screen.queryByRole("dialog", { name: "자막 창 위치" }));
      if (command === "set_window_placement") return Promise.resolve({ anchor: args?.anchor, configured: true });
      return Promise.resolve();
    });
    render(<App />);
    await screen.findByRole("dialog", { name: "자막 창 위치" });
    expect(screen.getByRole("button", { name: "오른쪽 기본" }).getAttribute("aria-pressed")).toBe("true");
    expect(chooserWasVisible).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "왼쪽" }));
    fireEvent.click(screen.getByRole("button", { name: "이 위치로 시작" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(bridge.invoke).toHaveBeenCalledWith("set_window_placement", { anchor: "left" });
  });
  it("reopens remembered placement and changes it during a live meeting", async () => {
    bridge.invoke.mockImplementation((command: string, args?: { anchor?: string }) => Promise.resolve(
      command === "load_settings" ? { settings, hasToken: true, snapshot: idle }
        : command === "load_window_placement" ? { anchor: "bottom", configured: true }
        : command === "set_window_placement" ? { anchor: args?.anchor, configured: true } : undefined,
    ));
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("show_main_window"));
    expect(screen.queryByRole("dialog")).toBeNull();
    emit("client-state", { ...idle, phase: "live" });
    fireEvent.click(screen.getByText("창 도구"));
    fireEvent.click(screen.getByRole("button", { name: "창 위치" }));
    expect(screen.getByRole("button", { name: "아래쪽" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "위쪽" }));
    fireEvent.click(screen.getByRole("button", { name: "위치 적용" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(bridge.invoke).toHaveBeenCalledWith("set_window_placement", { anchor: "top" });
    expect(bridge.invoke.mock.calls.some(([name]) => name === "save_settings" || name === "meeting_control")).toBe(false);
  });
  it("keeps the dialog on apply failure and restores focus after Escape", async () => {
    bridge.invoke.mockImplementation((command: string) => command === "set_window_placement"
      ? Promise.reject("위치를 저장하지 못했습니다.")
      : Promise.resolve(command === "load_settings" ? { settings, hasToken: true, snapshot: idle }
        : command === "load_window_placement" ? { anchor: "right", configured: true } : undefined));
    render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("show_main_window"));
    const opener = screen.getByText("창 도구").closest("summary")!;
    fireEvent.click(opener);
    fireEvent.click(screen.getByRole("button", { name: "창 위치" }));
    fireEvent.click(screen.getByRole("button", { name: "위치 적용" }));
    await screen.findByText("위치를 저장하지 못했습니다.");
    expect(screen.getByRole("dialog")).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });
});

describe("background and saved meeting access", () => {
  it("hides without meeting control and shows native queue errors", async () => {
    render(<App />); await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    emit("client-state", { ...idle, phase: "live" });
    fireEvent.click(screen.getByRole("button", { name: "창 숨기기 · 회의와 캡처 유지" }));
    expect(bridge.invoke).toHaveBeenCalledWith("hide_main_window");
    expect(bridge.invoke.mock.calls.some(([name]) => name === "meeting_control")).toBe(false);
    emit("client-control-error", "대기열이 가득 찼습니다.");
    expect(screen.getByRole("alert").textContent).toContain("대기열이 가득 찼습니다.");
  });
  it("uses one archive entry to open the acknowledged ended meeting without duplicate note buttons", async () => {
    bridge.invoke.mockImplementation((name, args) => Promise.resolve(name === "load_settings" ? { settings, hasToken: true, snapshot: idle } : name === "load_window_placement" ? { anchor: "right", configured: true } : name === "library_request" ? args.request.op === "list" ? [] : { id: "saved-meeting", title: "Saved", status: "completed", started_at: 0, captions: [], notices: [], notes: "Prior notes" } : undefined));
    render(<App />); await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    expect(screen.queryByRole("button", { name: "회의 기록 열기" })).toBeNull();
    emit("client-state", { ...idle, endedMeetingId: "saved-meeting" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "회의 기록 열기" })).toBeNull();
    expect(screen.getAllByRole("button", { name: "회의록 보관함" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "회의록 보관함" }));
    await screen.findByText("Prior notes");
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "get", meeting_id: "saved-meeting" } });
    expect(bridge.invoke.mock.calls.some(([name, args]) => name === "library_request" && args.request.op === "generate")).toBe(false);
  });
});

describe("capture error chrome visibility", () => {
  it("keeps live chrome revealed for native permission/error states and recovers on healthy state", async () => {
    const { container } = render(<App />); await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    emit("client-state", { ...idle, phase: "live" });
    const window = container.querySelector("main")!;
    for (const kind of ["permission", "error", "limit"]) {
      emit("screen-capture-state", { enabled: true, mode: "auto", state: kind, message: "권한과 캡처 상태 확인", savedCount: 0, droppedCount: 0 });
      await waitFor(() => expect(window.classList.contains("has-error")).toBe(true));
      emit("screen-capture-state", { enabled: true, mode: "auto", state: "waiting", message: "공유 대기", savedCount: 0, droppedCount: 0 });
      await waitFor(() => expect(window.classList.contains("has-error")).toBe(false));
    }
  });
});

describe("reading accessibility", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => localStorage.clear());
  it("enlarges all text to 200 percent by keyboard and restores the default", async () => {
    const { container } = render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    fireEvent.keyDown(document, { key: "+", metaKey: true });
    expect(document.documentElement.style.fontSize).toBe("20px");
    expect(container.querySelector(".large-text")).not.toBeNull();
    for (let i = 0; i < 3; i++) fireEvent.keyDown(document, { key: "+", metaKey: true });
    expect(document.documentElement.style.fontSize).toBe("32px");
    expect(container.querySelector(".large-text")).not.toBeNull();
    fireEvent.keyDown(document, { key: "0", metaKey: true });
    expect(document.documentElement.style.fontSize).toBe("16px");
  });
  it("announces only final bilingual captions and marks each language", async () => {
    const { container } = render(<App />);
    await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    emit("server-event", { type: "session.ready", session_id: "a", event_seq: 0 });
    caption("speech", 1, "hello", 0);
    expect(screen.getByRole("log").children).toHaveLength(0);
    emit("server-event", { type: "caption.final", session_id: "a", event_seq: 2, source: "mic", utterance_id: "speech", source_revision: 2, translation_revision: 1, language: "en", target_language: "ko", text: "hello", translation: "안녕하세요", status: "ok" });
    expect(screen.getByRole("log").children).toHaveLength(1);
    expect(container.querySelector(".source-text")?.getAttribute("lang")).toBe("en");
    expect(container.querySelector(".translation")?.getAttribute("lang")).toBe("ko");
    caption("next", 3, "new draft", 16000);
    expect(screen.getByRole("log").children).toHaveLength(1);
  });
});

it("does not let a silent finalized segment displace readable captions", async () => {
  const { container } = render(<App />);
  await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
  emit("server-event", { type: "session.ready", session_id: "a", event_seq: 0 });
  emit("server-event", { type: "caption.final", session_id: "a", event_seq: 1, source: "system", utterance_id: "silence", text: "", translation: "", status: "no_speech" });
  expect(container.querySelectorAll("article")).toHaveLength(0);
  expect(screen.getByRole("log").children).toHaveLength(0);
});

it("hides a finalized non-speech segment but keeps an unrecognized speech warning", async () => {
  const { container } = render(<App />);
  await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
  emit("server-event", { type: "session.ready", session_id: "a", event_seq: 0 });
  emit("server-event", { type: "caption.started", session_id: "a", event_seq: 1, source: "system", utterance_id: "noise" });
  emit("server-event", { type: "caption.ended", session_id: "a", event_seq: 2, source: "system", utterance_id: "noise" });
  emit("server-event", { type: "source.final", session_id: "a", event_seq: 3, source: "system", utterance_id: "noise", source_revision: 1, text: "" });
  emit("server-event", { type: "caption.final", session_id: "a", event_seq: 4, source: "system", utterance_id: "noise", source_revision: 1, text: "", translation: "", status: "no_speech" });
  expect(container.querySelectorAll("article")).toHaveLength(0);
  expect(screen.queryByText("일치하는 자막이 없습니다.")).toBeNull();
  emit("server-event", { type: "caption.final", session_id: "a", event_seq: 5, source: "system", utterance_id: "missed", text: "", translation: "", status: "empty_asr" });
  expect(screen.getByText("인식된 음성이 없습니다")).toBeTruthy();
});

describe("numbered speaker captions",()=>{
  it("filters a returning voice across turns and copies its bilingual timestamped caption",async()=>{
    const {container}=render(<App/>);
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
    for (const [index,number] of [1,2,1].entries()) {
      emit("server-event",{type:"caption.final",session_id:"a",event_seq:index+1,utterance_id:`u${index}`,source:"system",speaker_id:number,speaker_status:"matched",speaker_scope:"meeting",start_sample:index*16000,text:`source ${index}`,translation:`번역 ${index}`,status:"ok"});
    }
    expect(container.querySelectorAll("article")).toHaveLength(3);
    fireEvent.click(screen.getByRole("button",{name:"화자 필터"}));
    fireEvent.change(screen.getByLabelText("화자"),{target:{value:"meeting:1"}});
    expect(container.querySelectorAll("article")).toHaveLength(2);
    expect(container.querySelector("article .speaker-number")?.getAttribute("aria-label")).toBe("화자 1");
    expect(screen.getByRole("log").textContent).toContain("source 0");expect(screen.getByRole("log").textContent).not.toContain("source 1");
    fireEvent.click(screen.getByRole("button",{name:"00:02 자막 도구"}));
    fireEvent.click(screen.getByRole("button",{name:"자막 복사"}));
    await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("copy_notes",{text:"[00:02] 화자 1\nsource 2\n번역 2"}));
    expect(screen.getByRole("button",{name:"자막 복사됨"})).toBeTruthy();
    emit("server-event",{type:"caption.final",session_id:"a",event_seq:4,utterance_id:"u3",source:"system",speaker_id:2,speaker_status:"matched",speaker_scope:"meeting",start_sample:48000,text:"hidden other speaker",translation:"다른 화자",status:"ok"});
    expect(screen.getByRole("log").textContent).not.toContain("hidden other speaker");expect(container.querySelectorAll("article")).toHaveLength(2);
  });
});

it("persists recording preference immediately and restores it if saving fails",async()=>{
  render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
  openRecordingSettings();
  const checkbox=screen.getByRole("checkbox",{name:"전사 저장"}) as HTMLInputElement;
  const initial=checkbox.checked;
  fireEvent.click(checkbox);
  await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("save_settings",{settings:expect.objectContaining({saveTranscript:!initial}),token:null}));
  await waitFor(()=>expect(checkbox.disabled).toBe(false));
  bridge.invoke.mockImplementation((name:string)=>name==="save_settings"?Promise.reject("디스크 오류"):Promise.resolve(undefined));
  fireEvent.click(checkbox);
  await waitFor(()=>expect(checkbox.checked).toBe(!initial));
  expect(screen.getByRole("alert").textContent).toContain("전사 저장 선택을 기억하지 못했습니다.");
});

it("applies saved speaker annotations to finalized live captions without changing model text",async()=>{
 const base={revision:0,aliases:{},merges:{},overrides:{},bookmarks:[],raw_notes:"",can_undo:false,last_change:""};
 const original=bridge.invoke.getMockImplementation()!;
 bridge.invoke.mockImplementation((name,args)=>name==="library_request"&&args.request.op==="update_annotations"?Promise.resolve({...base,revision:2,aliases:{"1":"민수"},bookmarks:["a:u"],can_undo:true,last_change:"중요 표시"}):original(name,args));
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
 emit("server-event",{type:"session.ready",session_id:"a",event_seq:0,annotation_scope:"m",meeting_id:"m",annotations:base});
 emit("server-event",{type:"caption.final",session_id:"a",event_seq:1,utterance_id:"u",source:"system",annotation_scope:"m",speaker_id:1,speaker_status:"matched",text:"immutable source",translation:"확정 번역",status:"ok"});
 emit("server-event",{type:"meeting.annotations",session_id:"a",event_seq:2,annotation_scope:"m",annotations:{...base,revision:1,aliases:{"1":"민수"}}});
 expect(container.querySelector("article")?.textContent).toContain("민수 · 화자 1");
 fireEvent.click(screen.getByRole("button",{name:"00:00 자막 도구"}));
 fireEvent.click(screen.getByRole("button",{name:"00:00 자막 중요 표시"}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"update_annotations",meeting_id:"m",expected_revision:1,operation:{type:"bookmark",caption_key:"a:u",enabled:true}}}));
 await waitFor(()=>expect(screen.getByRole("button",{name:"00:00 자막 중요 표시"}).getAttribute("aria-pressed")).toBe("true"));
 expect(container.querySelector(".source-text")?.textContent).toBe("immutable source");expect(container.querySelector(".translation")?.textContent).toBe("확정 번역");
});

it("requires explicit transcript saving before starting with a saved preparation and consumes the selection on ready",async()=>{
 const prep={id:"prep-one",revision:3,title:"다음 준비 회의",agenda:"승인 여부 확인",language:"ko",scheduled_at:null,related_meeting_ids:[],related_meetings:[],archived:false,started_meeting_id:null,created_at:10,updated_at:20,brief:null,brief_stale:false,sources_unavailable:false,notice:""};
 bridge.invoke.mockImplementation(async(command,args)=>{
  if(command==="load_settings")return {settings:{...settings,saveTranscript:false},hasToken:true,snapshot:idle};
  if(command==="load_window_placement")return {anchor:"right",configured:true};
  const op=args?.request?.op;if(op==="list")return [];if(op==="catalog")return {folders:[],tags:[]};if(op==="preparations")return {items:[prep],next_cursor:null};if(op==="get_preparation")return prep;return undefined;
 });
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));fireEvent.click(screen.getByRole("button",{name:"회의록 보관함"}));fireEvent.click(screen.getByRole("button",{name:"회의 준비"}));await screen.findByRole("button",{name:/다음 준비 회의.*예정 일시 없음/});fireEvent.click(screen.getByRole("button",{name:/다음 준비 회의.*예정 일시 없음/}));await screen.findByRole("button",{name:"회의 시작에 사용"});fireEvent.click(screen.getByRole("button",{name:"회의 시작에 사용"}));
 await screen.findByRole("region",{name:"이번 회의 준비"});expect((screen.getByRole("button",{name:"자막 시작"}) as HTMLButtonElement).disabled).toBe(true);expect(bridge.invoke.mock.calls.some(([name])=>name==="start_meeting")).toBe(false);
 fireEvent.click(screen.getByRole("button",{name:"전사 저장을 켜고 준비 연결"}));await waitFor(()=>expect((screen.getByRole("button",{name:"자막 시작"}) as HTMLButtonElement).disabled).toBe(false));fireEvent.click(screen.getByRole("button",{name:"자막 시작"}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("start_meeting",{preparation:{id:"prep-one",revision:3},meetingTitle:prep.title}));
 emit("client-state",{...idle,phase:"live"});emit("server-event",{type:"session.ready",session_id:"started",event_seq:0,prepared_agenda:{...prep,prepared_at:20}});expect(screen.queryByRole("region",{name:"이번 회의 준비"})).toBeNull();expect(screen.getByLabelText(`사전에 작성한 아젠다 · ${prep.title}`)).toBeTruthy();
});

describe("quiet input controls", () => {
  it("uses saved choices at rest, saves a preflight toggle, and switches to runtime state only during capture", async () => {
    bridge.invoke.mockImplementation(command => Promise.resolve(command === "load_settings"
      ? {settings:{...settings,micEnabled:false},hasToken:true,snapshot:idle}
      : command === "load_window_placement" ? {anchor:"right",configured:true} : undefined));
    const {container}=render(<App/>);
    const mic=await screen.findByRole("button",{name:"마이크 전환"});
    await waitFor(()=>expect(mic.getAttribute("aria-pressed")).toBe("false"));
    expect((mic as HTMLButtonElement).disabled).toBe(false);
    expect(container.querySelector(".source-statuses")).toBeNull();
    expect(container.querySelector(".reading-status")).toBeNull();
    fireEvent.click(mic);
    await waitFor(()=>expect(mic.getAttribute("aria-pressed")).toBe("true"));
    expect(bridge.invoke).toHaveBeenCalledWith("save_settings",{settings:{...settings,micEnabled:true,saveTranscript:true},token:null});
    emit("client-state",{...idle,phase:"live",micEnabled:false});
    expect(mic.getAttribute("aria-pressed")).toBe("false");
    emit("client-state",{...idle,micEnabled:false});
    expect(mic.getAttribute("aria-pressed")).toBe("true");
  });
  it("rolls a failed preflight save back and keeps the failure actionable", async () => {
    render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    bridge.invoke.mockImplementation(command => command==="save_settings"?Promise.reject("disk full"):Promise.resolve());
    fireEvent.click(screen.getByRole("button",{name:"마이크 전환"}));
    await waitFor(()=>expect(screen.getByRole("alert").textContent).toContain("오디오 입력 선택을 기억하지 못했습니다"));
    expect(screen.getByRole("button",{name:"마이크 전환"}).getAttribute("aria-pressed")).toBe("true");
  });
  it("rejects an empty preflight input choice and displays only abnormal source details", async () => {
    const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
    fireEvent.click(screen.getByRole("button",{name:"마이크 전환"}));
    await waitFor(()=>expect((screen.getByRole("button",{name:"마이크 전환"}) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button",{name:"시스템 오디오 전환"}));
    await waitFor(()=>expect(screen.getByRole("alert").textContent).toContain("입력을 하나 이상 켜 주세요."));
    expect(screen.getByRole("button",{name:"시스템 오디오 전환"}).getAttribute("aria-pressed")).toBe("true");
    expect(bridge.invoke.mock.calls.some(([name,args])=>name==="save_settings"&&!args.settings.micEnabled&&!args.settings.systemEnabled)).toBe(false);
    emit("client-state",{...idle,phase:"live",micStatus:"permission.denied",systemStatus:"capture.started"});
    expect(container.querySelector(".input-notices")?.textContent).toBe("마이크 · 권한 필요 · 시스템 설정에서 허용");
    expect(screen.getByRole("button",{name:"시스템 오디오 전환"}).getAttribute("aria-describedby")?.split(/\s+/)).toContain("system-state");
    emit("client-state",{...idle,phase:"live",micStatus:"capture.started",systemStatus:"capture.started"});
    expect(container.querySelector(".input-notices")).toBeNull();
  });
});

describe("current speaker display",()=>{
 const start=(utterance:string,seq:number,source="mic",number:number|null=1)=>emit("server-event",{type:"caption.started",session_id:"a",event_seq:seq,source,utterance_id:utterance,start_sample:seq*1600,speaker_id:number,speaker_status:number?"matched":"pending"});
 const activeState={...idle,phase:"live",sessionId:"a"};
 function connected(){emit("client-state",activeState);emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});}
 it("shows the current numbered voice in its existing heading, clears muted/paused/disconnected turns and preserves both simultaneous inputs",async()=>{
  const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));connected();
  start("one",1);start("two",2,"system",2);
  expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(2);
  expect(screen.getAllByRole("img",{name:"말하는 중"})).toHaveLength(2);
  emit("client-state",{...activeState,micEnabled:false});
  expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(1);
  expect(container.querySelector(".paragraph.speaking .speaker-number")?.getAttribute("aria-label")).toBe("화자 2");
  emit("client-state",{...activeState,phase:"paused",paused:true});
  expect(screen.queryByRole("img",{name:"말하는 중"})).toBeNull();
  emit("client-state",activeState);
  expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(0);
  start("return",3,"mic",1);
  expect(container.querySelector(".paragraph.speaking .speaker-number")?.getAttribute("aria-label")).toBe("화자 1");
  emit("client-gap",{reason:"disconnected",interrupted:true});emit("client-state",{...activeState,phase:"reconnecting"});
  expect(screen.queryByRole("img",{name:"말하는 중"})).toBeNull();
  emit("client-state",activeState);
  expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(0);
 });
 it("does not invent a number before voice analysis or show late identity updates as live speech",async()=>{
  const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));connected();start("unknown",1,"mic",null);
  expect(container.querySelector(".paragraph.speaking .speaker-number")?.getAttribute("aria-label")).toBe("화자 확인 중");
  emit("server-event",{type:"caption.ended",session_id:"a",event_seq:2,source:"mic",utterance_id:"unknown"});
  emit("server-event",{type:"speaker.updated",session_id:"a",event_seq:3,source:"mic",utterance_id:"unknown",speaker_id:3,speaker_status:"new"});
  expect(screen.queryByRole("img",{name:"말하는 중"})).toBeNull();expect(container.querySelector(".speaker-number")?.getAttribute("aria-label")).toBe("화자 3");
 });
 it("clears stalled live numbers and paragraph emphasis while preserving the transcript and controls",async()=>{
  const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
  vi.useFakeTimers();
  try{
   connected();start("open",1,"system",2);emit("server-event",{type:"source.partial",session_id:"a",event_seq:2,source:"system",utterance_id:"open",source_revision:1,text:"A continuing source"});
   const activity={type:"speaker.activity",session_id:"a",source:"system",stream_id:"native:system",origin_sample:0,speaker_id:2,active:true,overlap:false,provisional:false};
   emit("server-event",{...activity,event_seq:3,version:1,observed_through_sample:16000,input_through_sample:20000});
   expect(container.querySelector(".live-source-number")?.textContent).toBe("2");expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(1);
   act(()=>vi.advanceTimersByTime(2000));
   expect(container.querySelector(".live-source-number")).toBeNull();expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(0);expect(container.querySelector(".source-text")?.textContent).toBe("A continuing source");expect(screen.getByRole("button",{name:"일시 정지"})).toBeTruthy();expect(screen.getByRole("button",{name:"시스템 오디오 전환"}).title).not.toContain("말하는 중");
   emit("server-event",{...activity,event_seq:4,version:2,observed_through_sample:32000,input_through_sample:36000});expect(container.querySelector(".live-source-number")?.textContent).toBe("2");expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(1);
  }finally{vi.useRealTimers();}
 });
 it("ignores an older initial settings snapshot after a newer live state arrives",async()=>{
  let load!:(value:unknown)=>void;
  bridge.invoke.mockImplementation(command=>command==="load_settings"?new Promise(resolve=>{load=resolve;}):Promise.resolve(command==="load_window_placement"?{anchor:"right",configured:true}:undefined));
  const {container}=render(<App/>);connected();start("live",1);
  await act(async()=>load({settings,hasToken:true,snapshot:idle}));
  expect(container.querySelector(".paragraph.speaking .speaker-number")?.getAttribute("aria-label")).toBe("화자 1");
  expect(screen.getByRole("button",{name:"회의 종료"})).toBeTruthy();
 });
});

it("clears only the affected current voice when a live input loses permission and does not revive it on recovery",async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
 emit("client-state",{...idle,phase:"live",sessionId:"a"});emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
 for(const [source,number] of [["mic",1],["system",2]] as const)emit("server-event",{type:"caption.started",session_id:"a",event_seq:number,source,utterance_id:source,speaker_id:number,speaker_status:"matched"});
 expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(2);
 emit("client-state",{...idle,phase:"live",sessionId:"a",micStatus:"permission.denied:microphone"});
 expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(1);
 expect(container.querySelector(".paragraph.speaking .speaker-number")?.getAttribute("aria-label")).toBe("화자 2");
 emit("client-state",{...idle,phase:"live",sessionId:"a",micStatus:"capture.started:microphone"});
 expect(container.querySelectorAll(".paragraph.speaking")).toHaveLength(1);
});

it("keeps recording settings outside the inert caption surface after a meeting ends",async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("load_settings"));
 emit("client-state",{...idle,phase:"live",sessionId:"a"});emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});
 emit("server-event",{type:"caption.final",session_id:"a",event_seq:1,source:"system",utterance_id:"one",text:"public speech",translation:"공개 음성",source_revision:1,translation_revision:1});
 emit("client-state",idle);
 const opener=screen.getByRole("button",{name:"설정"});opener.focus();openRecordingSettings();
 const dialog=screen.getByRole("dialog",{name:"서버 및 입력 설정"});
 expect(container.querySelector("main")?.contains(dialog)).toBe(true);expect(dialog.closest("[inert]")).toBeNull();expect((container.querySelector(".meeting-surface") as HTMLElement).inert).toBe(true);expect(container.querySelector(".meeting-surface")?.getAttribute("aria-hidden")).toBe("true");
 const close=screen.getByRole("button",{name:"설정 닫기"});expect(document.activeElement).toBe(close);
 fireEvent.keyDown(close,{key:"Escape"});expect(screen.queryByRole("dialog")).toBeNull();expect((container.querySelector(".meeting-surface") as HTMLElement).inert).toBe(false);expect(container.querySelector(".meeting-surface")?.hasAttribute("aria-hidden")).toBe(false);expect(document.activeElement).toBe(opener);
});


it("keeps paragraph tools out of the reading view until requested and closes them with Escape from either the trigger or an action",async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.listeners.has("server-event")).toBe(true));emit("server-event",{type:"session.ready",session_id:"a",event_seq:0});caption("one",1,"A readable caption",0);
 expect(screen.queryByRole("button",{name:"자막 복사"})).toBeNull();
 const opener=screen.getByRole("button",{name:"00:00 자막 도구"});fireEvent.click(opener);expect(screen.getByRole("button",{name:"자막 복사"})).toBeTruthy();fireEvent.keyDown(opener,{key:"Escape"});expect(screen.queryByRole("button",{name:"자막 복사"})).toBeNull();expect(document.activeElement).toBe(opener);
 fireEvent.click(opener);const copy=screen.getByRole("button",{name:"자막 복사"});act(()=>copy.focus());fireEvent.keyDown(copy,{key:"Escape"});expect(screen.queryByRole("button",{name:"자막 복사"})).toBeNull();expect(document.activeElement).toBe(opener);
});

it('opens a focused question scoped to a finalized paragraph without adding controls to the default reading view',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.listeners.has('server-event')).toBe(true));emit('client-state',{...idle,phase:'live',sessionId:'a'});emit('server-event',{type:'session.ready',session_id:'a',event_seq:0,annotation_scope:'m'});
 emit('server-event',{type:'caption.final',session_id:'a',event_seq:1,utterance_id:'u',source:'system',annotation_scope:'m',speaker_id:2,speaker_status:'matched',start_sample:32000,text:'A finalized source',translation:'확정 번역',status:'ok'});
 expect(screen.queryByRole('button',{name:'00:02 자막부터 질문'})).toBeNull();fireEvent.click(screen.getByRole('button',{name:'00:02 자막 도구'}));fireEvent.click(screen.getByRole('button',{name:'00:02 자막부터 질문'}));
 expect(screen.getByRole('button',{name:'회의 중 질문'}).getAttribute('aria-expanded')).toBe('true');expect((screen.getByRole('combobox',{name:'회의 중 질문 범위'}) as HTMLSelectElement).value).toBe('from');expect(screen.getByRole('option',{name:'00:02 · 화자 2부터'})).toBeTruthy();expect(document.activeElement).toBe(screen.getByRole('textbox',{name:'회의 중 질문 내용'}));
 fireEvent.change(screen.getByRole('textbox',{name:'회의 중 질문 내용'}),{target:{value:'Summarize this part'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('ask_live',{request:expect.objectContaining({evidence_scope:{kind:'from_caption',caption_key:'a:u'},include_notes:false,session_id:'a'})}));
});

it('finds and runs existing input actions with the keyboard without bypassing input validation',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));const reader=screen.getByRole('region',{name:'회의 자막'});act(()=>reader.focus());
 fireEvent.keyDown(document,{key:'k',metaKey:true});let input=screen.getByRole('combobox',{name:'명령 검색'});fireEvent.change(input,{target:{value:'mic'}});fireEvent.keyDown(input,{key:'Enter'});
 await waitFor(()=>expect(screen.getByRole('button',{name:'마이크 전환'}).getAttribute('aria-pressed')).toBe('false'));expect(document.activeElement).toBe(reader);expect(bridge.invoke.mock.calls.some(([name])=>name==='start_meeting')).toBe(false);
 fireEvent.keyDown(document,{key:'k',metaKey:true});input=screen.getByRole('combobox',{name:'명령 검색'});fireEvent.change(input,{target:{value:'system'}});fireEvent.keyDown(input,{key:'Enter'});
 await screen.findByText('입력을 하나 이상 켜 주세요.');expect(bridge.invoke.mock.calls.some(([name,args])=>name==='save_settings'&&!args.settings.micEnabled&&!args.settings.systemEnabled)).toBe(false);
});
it('opens one tool from commands and keeps an existing modal from competing for keyboard focus',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));fireEvent.click(screen.getByRole('button',{name:'설정'}));fireEvent.keyDown(document,{key:'k',metaKey:true});expect(screen.queryByRole('dialog',{name:'명령 찾기'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:/명령 찾기/}));const input=await screen.findByRole('combobox',{name:'명령 검색'});expect(screen.queryByRole('dialog',{name:'서버 및 입력 설정'})).toBeNull();fireEvent.change(input,{target:{value:'compose'}});fireEvent.keyDown(input,{key:'Enter'});
 const field=await screen.findByRole('textbox',{name:'발언 준비 원문'});await waitFor(()=>expect(document.activeElement).toBe(field));expect(screen.getByRole('button',{name:'발언 번역'}).getAttribute('aria-expanded')).toBe('true');
});
it('keeps unavailable live input commands disabled and uses the latest connection state when it becomes ready',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));emit('client-state',{...idle,phase:'reconnecting',sessionId:'a'});fireEvent.keyDown(document,{key:'k',ctrlKey:true});const input=screen.getByRole('combobox',{name:'명령 검색'});fireEvent.change(input,{target:{value:'mic'}});fireEvent.keyDown(input,{key:'Enter'});expect(screen.getByRole('option').getAttribute('aria-disabled')).toBe('true');expect(bridge.invoke.mock.calls.some(([name])=>name==='meeting_control')).toBe(false);
 emit('client-state',{...idle,phase:'live',sessionId:'a'});expect(screen.getByRole('option').getAttribute('aria-disabled')).toBe('false');fireEvent.keyDown(input,{key:'Enter'});await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_control',{action:'sources',mic:false,system:undefined}));
});

it('opens recording settings after the command dialog has released its focus trap',async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));screen.getByRole('button',{name:'설정'}).focus();fireEvent.keyDown(document,{key:'k',metaKey:true});const input=screen.getByRole('combobox',{name:'명령 검색'});fireEvent.change(input,{target:{value:'기록 설정'}});fireEvent.keyDown(input,{key:'Enter'});
 await screen.findByRole('dialog',{name:'서버 및 입력 설정'});expect(screen.getByRole('tab',{name:'기록'}).getAttribute('aria-selected')).toBe('true');expect(screen.queryByRole('dialog',{name:'명령 찾기'})).toBeNull();expect(document.activeElement).toBe(screen.getByRole('button',{name:'설정 닫기'}));expect((container.querySelector('.meeting-surface') as HTMLElement).inert).toBe(true);
 fireEvent.keyDown(document.activeElement!,{key:'Escape'});await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole('button',{name:'설정'})));expect(screen.queryByRole('dialog')).toBeNull();
});


it('opens the participant preview from commands without starting capture and restores focus on Escape',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));screen.getByRole('button',{name:'설정'}).focus();fireEvent.keyDown(document,{key:'k',metaKey:true});const input=screen.getByRole('combobox',{name:'명령 검색'});fireEvent.change(input,{target:{value:'참가자 안내'}});fireEvent.keyDown(input,{key:'Enter'});
 const field=await screen.findByRole('region',{name:'참가자 안내 문구'});await waitFor(()=>expect(document.activeElement).toBe(field));expect(screen.queryByRole('dialog',{name:'명령 찾기'})).toBeNull();expect(bridge.invoke.mock.calls.some(([name])=>['start_meeting','copy_notes','screen_capture_configure'].includes(name))).toBe(false);
 fireEvent.keyDown(field,{key:'Escape'});await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole('button',{name:'설정'})));expect(screen.queryByRole('dialog')).toBeNull();
 openRecordingSettings();expect(screen.queryByRole('region',{name:'참가자 안내 문구'})).toBeNull();
});

it('renders mixed speaker parts as original/translation pairs and filters the actual child voice',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.listeners.has('server-event')).toBe(true));
 emit('server-event',{type:'session.ready',session_id:'a',event_seq:0,annotation_scope:'meeting'});
 const parts=[{index:0,text:'Yes.',translation:'네.',start_sample:0,end_sample:4000,speaker_id:1,speaker_status:'matched',status:'ok'},{index:1,text:' Next week.',translation:'다음 주에요.',start_sample:6000,end_sample:14000,speaker_id:9,speaker_status:'matched',status:'ok'}];
 emit('server-event',{type:'source.final',session_id:'a',event_seq:1,source:'system',utterance_id:'u',source_revision:1,translation_revision:1,start_sample:0,end_sample:16000,language:'en',target_language:'ko',annotation_scope:'meeting',text:'Yes. Next week.',parts});
 emit('server-event',{type:'caption.final',session_id:'a',event_seq:2,source:'system',utterance_id:'u',source_revision:1,translation_revision:1,start_sample:0,end_sample:16000,language:'en',target_language:'ko',annotation_scope:'meeting',text:'Yes. Next week.',translation:'네.\n\n다음 주에요.',parts,status:'ok'});
 expect(document.querySelectorAll('.paragraph')).toHaveLength(2);expect(document.querySelectorAll('.paragraph')[1].textContent).toContain('Next week.');expect(document.querySelectorAll('.paragraph')[1].textContent).toContain('다음 주에요.');expect(screen.getByRole('button',{name:'화자 9 관리'})).toBeTruthy();
 fireEvent.click(screen.getByRole('button',{name:'화자 필터'}));fireEvent.change(screen.getByRole('combobox',{name:'화자'}),{target:{value:'meeting:9'}});expect(document.querySelectorAll('.paragraph')).toHaveLength(1);expect(document.querySelector('.paragraph')?.textContent).toContain('Next week.');
});


it('applies the command palette pin action to the native window before updating its selected state',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 fireEvent.keyDown(document,{key:'k',metaKey:true});fireEvent.change(screen.getByRole('combobox',{name:'명령 검색'}),{target:{value:'pin'}});fireEvent.keyDown(screen.getByRole('combobox',{name:'명령 검색'}),{key:'Enter'});
 await waitFor(()=>expect(bridge.setAlwaysOnTop).toHaveBeenCalledWith(false));
 fireEvent.click(screen.getByText('창 도구'));expect(screen.getByRole('button',{name:'항상 위에'}).getAttribute('aria-pressed')).toBe('false');
});
it('keeps the previous pin state and exposes a native failure from a palette action',async()=>{
 bridge.setAlwaysOnTop.mockRejectedValueOnce('창 고정을 바꾸지 못했습니다.');render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 fireEvent.keyDown(document,{key:'k',metaKey:true});fireEvent.change(screen.getByRole('combobox',{name:'명령 검색'}),{target:{value:'pin'}});fireEvent.keyDown(screen.getByRole('combobox',{name:'명령 검색'}),{key:'Enter'});
 await screen.findByText('창 고정을 바꾸지 못했습니다.');fireEvent.click(screen.getByText('창 도구'));expect(screen.getByRole('button',{name:'항상 위에'}).getAttribute('aria-pressed')).toBe('true');
});

it("sends an optional one-meeting title without persisting it and removes the title editor after ending",async()=>{
 render(<App/>);const input=await screen.findByRole('textbox',{name:'회의 제목 (선택)'});await waitFor(()=>expect((input as HTMLInputElement).disabled).toBe(false));
 fireEvent.change(input,{target:{value:'  Vertica integration  '}});fireEvent.click(screen.getByRole('button',{name:'자막 시작'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('start_meeting',{meetingTitle:'Vertica integration'}));
 const saves=bridge.invoke.mock.calls.filter(([name])=>name==='save_settings');expect(saves.every(([,args])=>!('meetingTitle' in args.settings))).toBe(true);
 emit('client-state',{...idle,phase:'live'});expect(screen.queryByRole('textbox',{name:'회의 제목 (선택)'})).toBeNull();
 emit('client-state',{...idle,phase:'idle'});expect(screen.queryByRole('textbox',{name:'회의 제목 (선택)'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'자막 시작'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('start_meeting'));
});

it('starts native dragging from blank titlebar or logo, while leaving window buttons alone',async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 fireEvent.mouseDown(container.querySelector('.window-drag-space')!,{button:0});await waitFor(()=>expect(bridge.startDragging).toHaveBeenCalledOnce());
 fireEvent.mouseDown(screen.getByRole('button',{name:'회의록 보관함'}),{button:0});fireEvent.mouseDown(container.querySelector('.topbar')!,{button:2});expect(bridge.startDragging).toHaveBeenCalledOnce();
 fireEvent.mouseDown(container.querySelector('.brand-mark')!,{button:0});await waitFor(()=>expect(bridge.startDragging).toHaveBeenCalledTimes(2));
});
it('shows the optional title before languages without starting capture or persisting the title',async()=>{
 const {container}=render(<App/>);await screen.findByRole('heading',{name:'회의를 준비해볼까요?'});
 expect(container.querySelector('.meeting-start input')).toBe(screen.getByRole('textbox',{name:'회의 제목 (선택)'}));
 expect(screen.getAllByRole('button',{name:'인식·번역 언어 선택'})).toHaveLength(1);
 expect(container.querySelector('.meeting-title-entry')).toBeNull();expect(screen.getByText('마이크',{selector:'.input-choice-label'})).toBeTruthy();
 expect(bridge.invoke.mock.calls.some(([name])=>name==='start_meeting'||name==='save_settings')).toBe(false);
});

it('starts following after title editing instead of treating setup focus as reading old captions',async()=>{
 render(<App/>);const title=await screen.findByRole('textbox',{name:'회의 제목 (선택)'});
 await waitFor(()=>expect((title as HTMLInputElement).disabled).toBe(false));
 fireEvent.pointerDown(title);fireEvent.focus(title);fireEvent.keyDown(title,{key:'ArrowLeft'});fireEvent.change(title,{target:{value:'Speech review'}});
 fireEvent.click(screen.getByRole('button',{name:'자막 시작'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('start_meeting',{meetingTitle:'Speech review'}));
 emit('client-state',{...idle,phase:'connecting'});expect(screen.getByRole('button',{name:'자동 따라가기'}).getAttribute('aria-pressed')).toBe('true');
});
it('resets an explicitly held previous meeting when a new meeting starts',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 emit('server-event',{type:'session.ready',session_id:'a',event_seq:0});caption('old',1,'Previous meeting',0);
 fireEvent.click(screen.getByRole('button',{name:'자동 따라가기'}));expect(screen.getByRole('button',{name:'자동 따라가기'}).getAttribute('aria-pressed')).toBe('false');
 fireEvent.click(screen.getByRole('button',{name:'자막 시작'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('start_meeting'));
 expect(screen.getByRole('button',{name:'자동 따라가기'}).getAttribute('aria-pressed')).toBe('true');
});

it('uses settings tabs without a separate recording launcher and preserves unsaved general fields',async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 expect(screen.queryByRole('button',{name:'기록 설정'})).toBeNull();expect(container.querySelector('.capture-settings-button')).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'설정'}));
 const general=screen.getByRole('tab',{name:'일반'}),recording=screen.getByRole('tab',{name:'기록'});
 expect(general.getAttribute('aria-selected')).toBe('true');
 fireEvent.click(screen.getByText('서버 연결',{selector:'summary'}));fireEvent.change(screen.getByLabelText('서버 주소'),{target:{value:'ws://draft.invalid/ws'}});
 fireEvent.keyDown(general,{key:'ArrowRight'});expect(document.activeElement).toBe(recording);expect(recording.getAttribute('aria-selected')).toBe('true');
 expect(screen.getByRole('tabpanel',{name:'기록'})).toBeTruthy();expect(screen.getByRole('checkbox',{name:'전사 저장'})).toBeTruthy();
 expect(screen.queryByRole('button',{name:'설정 저장'})).toBeNull();
 fireEvent.keyDown(recording,{key:'Home'});expect(document.activeElement).toBe(general);expect((screen.getByLabelText('서버 주소') as HTMLInputElement).value).toBe('ws://draft.invalid/ws');
 expect(bridge.invoke.mock.calls.some(([name])=>['save_settings','screen_capture_configure','start_meeting'].includes(name))).toBe(false);
 fireEvent.keyDown(general,{key:'End'});expect(document.activeElement).toBe(recording);fireEvent.click(screen.getByRole('button',{name:'기록 설정 완료'}));
 expect(screen.queryByRole('dialog')).toBeNull();expect(document.activeElement).toBe(screen.getByRole('button',{name:'설정'}));
});
it('keeps help inside the recording settings flow and returns to its trigger without closing the tab',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));openRecordingSettings();
 const trigger=screen.getByRole('button',{name:'기록 안내'});fireEvent.click(trigger);
 fireEvent.keyDown(screen.getByRole('button',{name:'도움말 닫기'}),{key:'Escape'});
 expect(screen.getByRole('tab',{name:'기록'}).getAttribute('aria-selected')).toBe('true');expect(document.activeElement).toBe(trigger);
 expect(screen.getByRole('checkbox',{name:'전사 저장'})).toBeTruthy();
});

it('saves only recording changes while general settings are still a draft',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));fireEvent.click(screen.getByRole('button',{name:'설정'}));
 fireEvent.click(screen.getByText('서버 연결',{selector:'summary'}));fireEvent.change(screen.getByLabelText('서버 주소'),{target:{value:'ws://unsaved.invalid/ws'}});
 fireEvent.click(screen.getByRole('tab',{name:'기록'}));fireEvent.click(screen.getByRole('checkbox',{name:'원본 음성 저장'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('save_settings',{settings:expect.objectContaining({endpoint:settings.endpoint,saveAudio:true}),token:null}));
 fireEvent.click(screen.getByRole('tab',{name:'일반'}));expect((screen.getByLabelText('서버 주소') as HTMLInputElement).value).toBe('ws://unsaved.invalid/ws');
});

it('opens general settings from the native tray without starting or saving a meeting',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.listeners.has('show-settings')).toBe(true));
 fireEvent.click(screen.getByRole('button',{name:'설정'}));fireEvent.click(screen.getByRole('tab',{name:'기록'}));
 emit('show-settings',{});expect(screen.getByRole('tab',{name:'일반'}).getAttribute('aria-selected')).toBe('true');
 expect(screen.getAllByRole('dialog')).toHaveLength(1);
 expect(bridge.invoke.mock.calls.some(([name])=>['start_meeting','save_settings','screen_capture_configure'].includes(name))).toBe(false);
});

it('preserves an open library when tray settings temporarily cover it',async()=>{
 const base=bridge.invoke.getMockImplementation()!;
 bridge.invoke.mockImplementation((name,args)=>name==='library_request'?new Promise(()=>{}):base(name,args));
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.listeners.has('show-settings')).toBe(true));
 fireEvent.click(screen.getByRole('button',{name:'회의록 보관함'}));const library=screen.getByRole('dialog',{name:'회의록 모음'}),search=screen.getByRole('textbox',{name:'회의록 검색'});
 fireEvent.change(search,{target:{value:'작성 중 검색'}});emit('show-settings',{});
 expect(library.isConnected).toBe(true);expect(library.hidden).toBe(true);expect(screen.getAllByRole('dialog')).toHaveLength(1);
 fireEvent.keyDown(screen.getByRole('button',{name:'설정 닫기'}),{key:'Escape'});
 expect(screen.getByRole('dialog',{name:'회의록 모음'})).toBe(library);expect((search as HTMLInputElement).value).toBe('작성 중 검색');
 expect((container.querySelector('.meeting-surface') as HTMLElement).inert).toBe(true);
});

it('finishes an untitled meeting into empty title preparation without quitting or changing records/settings',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 expect(screen.queryByRole('button',{name:'종료'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'자막 시작'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('start_meeting'));
 emit('client-state',{...idle,phase:'live',sessionId:'a'});emit('server-event',{type:'session.ready',session_id:'a',event_seq:0});caption('one',1,'Public speech',0);
 emit('client-state',idle);expect(screen.queryByRole('textbox',{name:'회의 제목 (선택)'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'자막 검색'}));fireEvent.change(screen.getByRole('textbox',{name:'이 창의 자막 검색'}),{target:{value:'Public'}});
 const before=bridge.invoke.mock.calls.length;
 fireEvent.click(screen.getByRole('button',{name:'종료'}));
 const title=await screen.findByRole('textbox',{name:'회의 제목 (선택)'});
 expect((title as HTMLInputElement).value).toBe('');await waitFor(()=>expect(document.activeElement).toBe(title));
 expect(screen.queryByText('Public speech')).toBeNull();expect(screen.queryByRole('textbox',{name:'이 창의 자막 검색'})).toBeNull();expect(screen.queryByRole('button',{name:'종료'})).toBeNull();
 expect(bridge.invoke.mock.calls.slice(before)).toEqual([]);
 // Both stale ready and translation packets must leave preparation intact.
 emit('server-event',{type:'session.ready',session_id:'a',event_seq:0,prepared_agenda:{title:'OLD'}});
 caption('late',99,'Late old speech',0);emit('client-gap',{reason:'Old delayed notice'});
 expect(screen.queryByText('Late old speech')).toBeNull();expect(screen.getByRole('textbox',{name:'회의 제목 (선택)'})).toBe(title);
 fireEvent.change(title,{target:{value:'Next meeting'}});fireEvent.click(screen.getByRole('button',{name:'자막 시작'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('start_meeting',{meetingTitle:'Next meeting'}));
 emit('client-state',{...idle,phase:'live',sessionId:'b'});emit('server-event',{type:'session.ready',session_id:'b',event_seq:0});
 emit('server-event',{type:'source.partial',session_id:'b',event_seq:1,source:'mic',utterance_id:'new',source_revision:1,text:'New speech'});
 expect(screen.getByText('New speech')).toBeTruthy();expect(screen.queryByText('Public speech')).toBeNull();expect(screen.queryByText('Old delayed notice')).toBeNull();
 emit('client-state',idle);fireEvent.click(screen.getByRole('button',{name:'종료'}));
 expect((await screen.findByRole('textbox',{name:'회의 제목 (선택)'} )as HTMLInputElement).value).toBe('');
 expect(bridge.invoke.mock.calls.some(([name])=>name==='quit_app'||name==='hide_main_window')).toBe(false);
});
it('closes open meeting tools on finish and preserves a persistent memo recovery draft',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 emit('client-state',{...idle,phase:'live',sessionId:'a'});
 emit('server-event',{type:'session.ready',session_id:'a',event_seq:0,meeting_id:'saved',annotation_scope:'saved'});caption('one',1,'Saved speech',0);
 emit('client-state',idle);fireEvent.click(screen.getByRole('button',{name:'메모·화자·중요 표시'}));
 fireEvent.change(screen.getByRole('textbox',{name:'개인 메모'}),{target:{value:'Keep draft'}});
 expect(localStorage.getItem('yeoul-memo-recovery:saved')).toBe('Keep draft');
 fireEvent.click(screen.getByRole('button',{name:'도구 닫기'}));fireEvent.click(screen.getByRole('button',{name:'종료'}));
 await screen.findByRole('heading',{name:'회의를 준비해볼까요?'});
 expect(screen.queryByRole('dialog',{name:'회의 도구'})).toBeNull();expect(screen.queryByRole('button',{name:'메모·화자·중요 표시'})).toBeNull();
 expect(localStorage.getItem('yeoul-memo-recovery:saved')).toBe('Keep draft');
});
it('hides both live and idle windows from the close button without quitting the app',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 emit('client-state',{...idle,phase:'live',sessionId:'a'});
 expect(screen.queryByRole('button',{name:'종료'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'창 숨기기 · 회의와 캡처 유지'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('hide_main_window'));
 emit('client-state',idle);expect(screen.queryByRole('textbox',{name:'회의 제목 (선택)'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'창 숨기기'}));await waitFor(()=>expect(bridge.invoke.mock.calls.filter(([name])=>name==='hide_main_window')).toHaveLength(2));
 expect(bridge.invoke.mock.calls.some(([name])=>name==='quit_app')).toBe(false);
});
it('clears a typed meeting title and copies transcription-only captions without a trailing newline',async()=>{
 render(<App/>);
 const title=await screen.findByRole('textbox',{name:'회의 제목 (선택)'});
 await waitFor(()=>expect((title as HTMLInputElement).disabled).toBe(false));
 fireEvent.change(title,{target:{value:'임시 제목'}});
 fireEvent.click(screen.getByRole('button',{name:'제목 지우기'}));
 expect((title as HTMLInputElement).value).toBe('');
 emit('client-state',{...idle,phase:'live',sessionId:'s-only'});
 emit('server-event',{type:'session.ready',session_id:'s-only',event_seq:0,transcription_only:true});
 emit('server-event',{type:'caption.final',session_id:'s-only',event_seq:1,source:'mic',utterance_id:'u1',text:'원문만 전사됨',translation:'',status:'ok',start_sample:16000*5,speaker_id:1,speaker_status:'matched',transcription_only:true});
 fireEvent.click(screen.getByRole('button',{name:'00:05 자막 도구'}));
 fireEvent.click(screen.getByRole('button',{name:'자막 복사'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:'[00:05] 화자 1\n원문만 전사됨'}));
});
it('opens live caption search with Cmd+F and settings with Cmd+,',async()=>{
 render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 fireEvent.keyDown(document,{key:',',metaKey:true});
 await screen.findByRole('dialog',{name:'서버 및 입력 설정'});
 fireEvent.click(screen.getByRole('button',{name:'설정 닫기'}));
 emit('client-state',{...idle,phase:'live',sessionId:'live-s'});
 fireEvent.keyDown(document,{key:'f',metaKey:true});
 expect(await screen.findByRole('textbox',{name:'이 창의 자막 검색'})).toBeTruthy();
});
it('shows a dismissible active speaker filter chip and copies all captions via command palette',async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 emit('client-state',{...idle,phase:'live',sessionId:'s-copy'});
 emit('server-event',{type:'session.ready',session_id:'s-copy',event_seq:0});
 emit('server-event',{type:'caption.final',session_id:'s-copy',event_seq:1,utterance_id:'u1',source:'mic',speaker_id:1,speaker_status:'matched',speaker_scope:'m',start_sample:0,text:'첫 발언',translation:'First turn',status:'ok'});
 emit('server-event',{type:'caption.final',session_id:'s-copy',event_seq:2,utterance_id:'u2',source:'system',speaker_id:2,speaker_status:'matched',speaker_scope:'m',start_sample:16000*3,text:'둘째 발언',translation:'',status:'ok',transcription_only:true});
 fireEvent.click(screen.getByRole('button',{name:'화자 필터'}));
 fireEvent.change(screen.getByLabelText('화자'),{target:{value:'m:1'}});
 fireEvent.click(screen.getByRole('button',{name:'화자 필터'}));
 expect(container.querySelectorAll('article')).toHaveLength(1);
 fireEvent.click(screen.getByRole('button',{name:'화자 필터 해제'}));
 expect(container.querySelectorAll('article')).toHaveLength(2);
 fireEvent.keyDown(document,{key:'k',metaKey:true});
 const cmd=await screen.findByRole('combobox',{name:'명령 검색'});
 fireEvent.change(cmd,{target:{value:'전체 자막 복사'}});
 fireEvent.keyDown(cmd,{key:'Enter'});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:'[00:00] 화자 1\n첫 발언\nFirst turn\n\n[00:03] 화자 2\n둘째 발언'}));
});
it('cycles through live search matches with Enter and Shift+Enter',async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 emit('client-state',{...idle,phase:'live',sessionId:'s-nav'});
 emit('server-event',{type:'session.ready',session_id:'s-nav',event_seq:0});
 emit('server-event',{type:'caption.final',session_id:'s-nav',event_seq:1,utterance_id:'u1',source:'mic',speaker_id:1,speaker_status:'matched',start_sample:0,text:'여울 첫번째 테스트',translation:'',status:'ok',transcription_only:true});
 emit('server-event',{type:'caption.final',session_id:'s-nav',event_seq:2,utterance_id:'u2',source:'mic',speaker_id:1,speaker_status:'matched',start_sample:16000*2,text:'여울 두번째 테스트',translation:'',status:'ok',transcription_only:true});
 fireEvent.keyDown(document,{key:'f',metaKey:true});
 const input=await screen.findByRole('textbox',{name:'이 창의 자막 검색'});
 fireEvent.change(input,{target:{value:'여울'}});
 expect(screen.getByRole('status',{name:'검색 결과 2개'}).textContent).toBe('1 / 2개');
 expect(container.querySelector('article[data-search-active="true"]')?.textContent).toContain('첫번째');
 fireEvent.keyDown(input,{key:'Enter'});
 expect(screen.getByRole('status',{name:'검색 결과 2개'}).textContent).toBe('2 / 2개');
 expect(container.querySelector('article[data-search-active="true"]')?.textContent).toContain('두번째');
 fireEvent.keyDown(input,{key:'Enter',shiftKey:true});
 expect(screen.getByRole('status',{name:'검색 결과 2개'}).textContent).toBe('1 / 2개');
});
it('supports Cmd+L for library, Cmd+S in settings, and one-click reset on empty live search',async()=>{
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 fireEvent.keyDown(document,{key:'l',metaKey:true});
 await screen.findByRole('dialog',{name:'회의록 모음'});
 fireEvent.click(screen.getByRole('button',{name:'회의록 닫기'}));
 fireEvent.keyDown(document,{key:',',metaKey:true});
 const settingsDialog=await screen.findByRole('dialog',{name:'서버 및 입력 설정'});
 fireEvent.keyDown(settingsDialog,{key:'s',metaKey:true});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('save_settings',expect.anything()));
 emit('client-state',{...idle,phase:'live',sessionId:'s-reset'});
 emit('server-event',{type:'session.ready',session_id:'s-reset',event_seq:0});
 emit('server-event',{type:'caption.final',session_id:'s-reset',event_seq:1,utterance_id:'u1',source:'mic',speaker_id:1,speaker_status:'matched',start_sample:0,text:'여울 테스트',translation:'',status:'ok',transcription_only:true});
 fireEvent.keyDown(document,{key:'f',metaKey:true});
 fireEvent.change(await screen.findByRole('textbox',{name:'이 창의 자막 검색'}),{target:{value:'없는단어'}});
 expect(container.querySelectorAll('article')).toHaveLength(0);
 fireEvent.click(screen.getByRole('button',{name:'검색어 지우기'}));
 expect((screen.getByRole('textbox',{name:'이 창의 자막 검색'}) as HTMLInputElement).value).toBe('');
 expect(container.querySelector('article')?.textContent).toContain('여울 테스트');
 fireEvent.change(screen.getByRole('textbox',{name:'이 창의 자막 검색'}),{target:{value:'없는단어'}});
 fireEvent.click(await screen.findByRole('button',{name:'검색·필터 해제'}));
 expect(container.querySelector('article')?.textContent).toContain('여울 테스트');
});
it('switches theme, compact density, hide-source mode, and runs server connection test',async()=>{
 const baseInvoke=bridge.invoke.getMockImplementation()!;
 bridge.invoke.mockImplementation((cmd:string,args?:unknown)=>{
  if(cmd==='test_server_connection')return Promise.resolve({ok:true,latency_ms:14,loaded_models:['cohere_asr','qwen_mt'],model_prewarm:'ready'});
  return baseInvoke(cmd,args);
 });
 const {container}=render(<App/>);await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('load_settings'));
 fireEvent.keyDown(document,{key:'/',metaKey:true});
 await screen.findByRole('dialog',{name:'키보드 단축키'});
 fireEvent.keyDown(document,{key:'Escape'});
 expect(screen.queryByRole('dialog',{name:'키보드 단축키'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'설정'}));
 fireEvent.change(screen.getByRole('combobox',{name:'화면 테마'}),{target:{value:'light'}});
 expect(document.documentElement.dataset.theme).toBe('light');
 fireEvent.change(screen.getByRole('combobox',{name:'창 투명도'}),{target:{value:'85'}});
 expect(container.querySelector('main.window')?.getAttribute('data-opacity')).toBe('85');
 fireEvent.change(screen.getByRole('combobox',{name:'자막 간격'}),{target:{value:'compact'}});
 expect(container.querySelector('main.window')?.className).toContain('density-compact');
 fireEvent.click(screen.getByRole('button',{name:'번역 있을 때 원문 숨기기'}));
 expect(container.querySelector('main.window')?.className).toContain('hide-translated-source');
 fireEvent.click(screen.getByText('서버 연결',{selector:'summary'}));
 fireEvent.click(screen.getByRole('button',{name:'서버 연결 테스트'}));
 await screen.findByText(/연결됨 · 14ms · 준비 완료/);
 expect(screen.getByText(/Cohere Transcribe 2\.0, Qwen 3\.8 27B/)).toBeTruthy();
 expect(bridge.invoke).toHaveBeenCalledWith('test_server_connection',{endpoint:'ws://127.0.0.1:8765/ws',token:null});
 fireEvent.click(screen.getByRole('button',{name:'설정 닫기'}));
 emit('client-state',{...idle,phase:'live',sessionId:'s-short',micEnabled:true,systemEnabled:true});
 fireEvent.keyDown(document,{key:'M',metaKey:true,shiftKey:true});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_control',{action:'sources',mic:false,system:undefined}));
 fireEvent.keyDown(document,{key:'P',metaKey:true,shiftKey:true});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('meeting_control',{action:'pause',mic:undefined,system:undefined}));
 document.documentElement.dataset.theme='dark';
});
