import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
const bridge = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: bridge.invoke }));
import { MeetingDetail, MeetingLibrary, mergeMeetingDetail } from "./MeetingLibrary";
const detail: MeetingDetail = {
  id: "session-a", title: "제품 회의", started_at: 1792000000, ended_at: 1792000600,
  status: "completed", caption_count: 1, notes: "기존 정리본 [C000001]", languages: ["ko", "en"], notices: [],
  captions: [{ id: "C000001", source: "mic", language: "ko", target_language: "en", text: "금요일에 다시 확인합시다.", translation: "Let's check again on Friday.", status: "final", start_sample: 0, end_sample: 16000 }],
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function mockRequests(extra?: (op: string, value: Record<string, unknown>) => unknown) {
  bridge.invoke.mockImplementation((command: string, args?: { request?: Record<string, unknown> }) => {
    if (command === "copy_notes" || command === "cancel_notes") return Promise.resolve();
    const value = args?.request ?? {};
    const special = extra?.(String(value.op), value);
    if (special !== undefined) return special;
    if (value.op === "retention_touch") return Promise.resolve({source_version:"initial",retired_session_ids:[]});
    if (value.op === "list") return Promise.resolve([detail]);
    if (value.op === "get") return Promise.resolve(detail);
    if (value.op === "generate") return Promise.resolve({ ...detail, notes: "새 회의록 [C000001]" });
    if (value.op === "save_notes") return Promise.resolve({ ...detail, notes: value.notes });
    return Promise.resolve({ ok: true });
  });
}
function regenerate() {
  fireEvent.click(screen.getByRole("button", { name: "다시 정리" }));
  fireEvent.click(screen.getByRole("button", { name: "새로 정리" }));
}
async function open() {
  fireEvent.click(await screen.findByRole("button", { name: /제품 회의.*자막/ }));
  await screen.findByRole("heading", { name: "제품 회의" });
}
beforeEach(() => { vi.spyOn(document,"hasFocus").mockReturnValue(true);bridge.invoke.mockReset(); mockRequests(); });
afterEach(cleanup);
it("keeps the shared speaker choices correct after merges and caption overrides",async()=>{
  const captions=[1,2,3].map((id,index)=>({...detail.captions[0],id:`C${id}`,speaker_id:id,speaker_status:"matched",start_sample:index*16000,end_sample:(index+1)*16000}));
  const annotations={revision:1,aliases:{},merges:{"2":1},overrides:{C3:9},bookmarks:[],raw_notes:"",can_undo:false,last_change:""};
  mockRequests(op=>op==='get'?Promise.resolve({...detail,captions,caption_count:3,annotations}):undefined);
  render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
  fireEvent.click(screen.getByRole('button',{name:'원문 전사 보기 (3)'}));
  fireEvent.click(screen.getAllByRole('button',{name:/자막 화자 수정/})[0]);
  const select=screen.getByRole('combobox',{name:/발화 화자/});
  expect(Array.from(select.querySelectorAll('option')).map(o=>o.value)).toEqual(['automatic','unknown','1','9']);
});
describe("meeting notes collection", () => {
  it("locks surrounding archive tools during backup and keeps Tab within available transfer controls",async()=>{
    const normal=bridge.invoke.getMockImplementation()!;let complete!:(value:unknown)=>void;
    bridge.invoke.mockImplementation((command,args)=>command==='archive_backup'?new Promise(resolve=>{complete=resolve;}):normal(command,args));
    const {container}=render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole('button',{name:/제품 회의/});
    fireEvent.click(screen.getByRole('button',{name:'질문·백업 도구 열기'}));fireEvent.click(screen.getByRole('button',{name:'보관함 백업·복구'}));fireEvent.click(screen.getByRole('button',{name:'전체 보관함 백업 저장'}));
    await waitFor(()=>expect(container.querySelector('.collection-workspace')?.hasAttribute('inert')).toBe(true));
    expect(container.querySelector('.library-search')?.hasAttribute('inert')).toBe(true);expect(container.querySelector('.library-scroll')?.hasAttribute('inert')).toBe(true);
    const cancel=screen.getByRole('button',{name:'백업 작업 취소'});cancel.focus();fireEvent.keyDown(cancel,{key:'Tab'});expect(document.activeElement).toBe(cancel);fireEvent.keyDown(cancel,{key:'Tab',shiftKey:true});expect(document.activeElement).toBe(cancel);
    await act(async()=>complete({cancelled:true}));await waitFor(()=>expect(container.querySelector('.library-search')?.hasAttribute('inert')).toBe(false));
  });

  it("returns focus to the collection after a confirmed merge without replacing the library surface",async()=>{
    const normal=bridge.invoke.getMockImplementation()!;let imported=false;
    const incoming={id:'new',title:'외부 회의',started_at:2,folder:'',trashed_at:null,current:null};
    const summary={meetings:1,new:1,copies:0,replacements:0,captions:0,screens:0,versions:0,questions:0,excluded_questions:0,preparation_snapshots:0,affected_current_questions:0,affected_current_preparations:0};
    bridge.invoke.mockImplementation((command,args)=>{
      if(command==='archive_backup'){
        if(args.action==='inspect')return Promise.resolve({selected:true,filename:'fixture.yeoulbackup',preview:{restore_token:'fixture',incoming:{created_at:1,bytes:100,counts:{meetings:1}},current:{meetings:1}}});
        if(args.action==='merge_list')return Promise.resolve({items:[incoming],total:1,next_offset:null,folders:['']});
        if(args.action==='merge_preview')return Promise.resolve({review_token:'review',selection:[{id:'new',action:'import'}],summary});
        if(args.action==='merge'){imported=true;return Promise.resolve({state:'done',merged:true,recovery_id:'fixture-recovery',meeting_ids:['new'],summary});}
        return Promise.resolve({});
      }
      if(command==='library_request'&&args.request.op==='list'&&imported)return Promise.resolve([detail,{...detail,id:'new',title:'외부 회의'}]);
      return normal(command,args);
    });
    const {container}=render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole('button',{name:/제품 회의/});const surface=container.querySelector('.meeting-library');
    fireEvent.click(screen.getByRole('button',{name:'질문·백업 도구 열기'}));fireEvent.click(screen.getByRole('button',{name:'보관함 백업·복구'}));fireEvent.click(screen.getByRole('button',{name:'백업 파일 검토'}));
    fireEvent.click(await screen.findByRole('checkbox',{name:'외부 회의 가져오기'}));fireEvent.click(screen.getByRole('button',{name:'선택 확인'}));fireEvent.click(await screen.findByRole('checkbox',{name:'선택 병합 내용 확인'}));fireEvent.click(screen.getByRole('button',{name:'가져오기'}));
    fireEvent.click(await screen.findByRole('button',{name:'가져온 보관함 열기'}));await screen.findByRole('button',{name:/외부 회의/});
    await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole('textbox',{name:'회의록 검색'})));expect(container.querySelector('.meeting-library')).toBe(surface);expect(screen.getByRole('button',{name:/제품 회의/})).toBeTruthy();
  });

  it("returns from a whole-archive source to its exact citation and preserves the question draft",async()=>{
    const source={id:"E_session_a_C000001_0",meeting_id:detail.id,meeting_title:detail.title,kind:"transcript",reference:"C000001",quote:detail.captions[0].text};
    const scope={selector:{},fingerprint:"a".repeat(64),meeting_count:1,source_characters:20,evidence_count:1,excluded_count:0,first_recorded_at:detail.started_at,last_recorded_at:detail.started_at,members:[{id:detail.id,title:detail.title,recorded_at:detail.started_at,notices:[]}],next_offset:null};
    const answer={id:"archive-answer",question:"무엇을 확인하나요?",language:"ko",created_at:1792000100,found:true,items:[{text:"금요일에 확인합니다.",sources:[source]}],meetings:[detail],meeting_ids:[detail.id],scanned_chunks:1,source_characters:20,collection_scope:scope};
    mockRequests(op=>op==="collection_scope"?Promise.resolve(scope):op==="collection_history"?Promise.resolve({items:[answer],next_cursor:null}):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
    fireEvent.click(screen.getByRole("button",{name:"질문·백업 도구 열기"}));fireEvent.click(screen.getByRole("button",{name:"폴더·전체 회의에 질문 열기"}));fireEvent.click(screen.getByRole("button",{name:"질문 범위 확인·새로고침"}));await screen.findByText(/^1개 회의$/);
    const wide=screen.getByRole("region",{name:"폴더와 전체 회의 질문"});fireEvent.click(wide.querySelector('.question-heading')!);
    await screen.findByText("금요일에 확인합니다.");fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"그대로 보관할 초안"}});
    fireEvent.click(screen.getByText("답변 당시 인용 1개"));const citation=screen.getByRole("button",{name:"제품 회의 · 원문 [C000001]"});fireEvent.click(citation);
    await screen.findByRole("heading",{name:"제품 회의"});fireEvent.click(screen.getByRole("button",{name:"회의록 목록으로"}));
    await waitFor(()=>expect(document.activeElement).toBe(citation));expect((screen.getByLabelText("회의 질문") as HTMLTextAreaElement).value).toBe("그대로 보관할 초안");
  });

  it("refreshes automatic completion in the list without dropping keyboard focus or showing a loading replacement",async()=>{
    vi.useFakeTimers();let completed=false;
    mockRequests(op=>op==="list"?Promise.resolve([{...detail,auto_notes:{state:completed?"completed":"queued",language:"ko",error:"",updated_at:1,revision:completed?2:1}}]):undefined);
    try {
      render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await act(async()=>{});
      fireEvent.click(screen.getByRole("button",{name:"선택한 회의에 질문"}));const checkbox=screen.getByRole("checkbox",{name:"질문 범위에 제품 회의 포함"});checkbox.focus();completed=true;
      await act(async()=>{await vi.advanceTimersByTimeAsync(2500);});
      expect(screen.getByRole("button",{name:/제품 회의.*자동 정리 완료/})).toBeTruthy();expect(document.activeElement).toBe(checkbox);
      expect(screen.getByRole("checkbox",{name:"질문 범위에 제품 회의 포함"})).toBe(checkbox);
      expect(screen.queryByText("회의 기록을 불러오는 중…")).toBeNull();
    } finally {vi.useRealTimers();}
  });
  it("removes a meeting from the question scope after acknowledged trash",async()=>{
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole("button",{name:/제품 회의/});fireEvent.click(screen.getByRole("button",{name:"선택한 회의에 질문"}));fireEvent.click(screen.getByLabelText("질문 범위에 제품 회의 포함"));await open();
    fireEvent.click(screen.getByRole("button",{name:"휴지통으로 이동"}));await screen.findByRole("button",{name:/제품 회의/});
    expect((screen.getByLabelText("질문 범위에 제품 회의 포함") as HTMLInputElement).checked).toBe(false);
  });
  it("keeps selected question meetings through filtering and submits their explicit scope",async()=>{
    mockRequests(op=>op==="question_history"?Promise.resolve({items:[],next_cursor:null}):op==="ask"?Promise.reject(new Error("model unavailable")):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole("button",{name:/제품 회의/});fireEvent.click(screen.getByRole("button",{name:"선택한 회의에 질문"}));fireEvent.click(screen.getByLabelText("질문 범위에 제품 회의 포함"));
    fireEvent.click(screen.getByRole("button",{name:"즐겨찾기"}));fireEvent.click(screen.getByRole("button",{name:"회의에 질문 열기"}));
    await waitFor(()=>expect(screen.queryByText("질문 기록을 불러오는 중…")).toBeNull());fireEvent.change(screen.getByLabelText("회의 질문"),{target:{value:"결정은?"}});fireEvent.click(screen.getByRole("button",{name:"질문하기"}));
    await screen.findByRole("alert");expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"ask",meeting_ids:[detail.id],question:"결정은?",language:"ko"}});
  });
  it("reopens the saved template choice and sends its identity through the generation transport", async () => {
    const template={id:"technical",revision:0,builtin:true,archived:false,name:"기술 검토",description:"",sections:[{title:"비교",guidance:""},{title:"결정",guidance:""}]};
    mockRequests(op=>op==="templates"?Promise.resolve([template]):op==="get"?Promise.resolve({...detail,notes_format:{style:"template",language:"en",template}}):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
    fireEvent.click(screen.getByText("정리 형식·언어",{exact:true}));
    await screen.findByRole("option",{name:"기술 검토"});
    expect((screen.getByLabelText("회의록 정리 형식") as HTMLSelectElement).value).toBe("template:technical");
    expect((screen.getByLabelText("회의록 작성 언어") as HTMLSelectElement).value).toBe("en");
    regenerate();await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"generate",meeting_id:detail.id,style:"template",template_id:"technical",language:"en"}}));
  });
  it("guards a dirty template draft when leaving the meeting",async()=>{
    const close=vi.fn();render(<MeetingLibrary active={false} onClose={close}/>);await open();
    fireEvent.click(screen.getByText("정리 형식·언어",{exact:true}));fireEvent.click(screen.getByText("내 템플릿 관리",{exact:true}));fireEvent.click(screen.getByRole("button",{name:"새 템플릿"}));
    fireEvent.change(screen.getByLabelText("템플릿 이름"),{target:{value:"작성 중"}});fireEvent.click(screen.getByRole("button",{name:"회의록 닫기"}));
    expect(close).not.toHaveBeenCalled();fireEvent.click(screen.getByRole("button",{name:"계속 수정"}));
    expect((screen.getByLabelText("템플릿 이름") as HTMLInputElement).value).toBe("작성 중");
  });
  it("keeps generation options folded with and without existing notes", async () => {
    const {container,unmount}=render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
    expect(container.querySelector('details.automatic-generation-settings')?.hasAttribute('open')).toBe(false);
    expect(container.querySelector('.library-notes')?.textContent).toContain('기존 정리본');
    unmount();mockRequests(op=>op==='get'?Promise.resolve({...detail,notes:null}):undefined);
    const empty=render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
    expect(empty.container.querySelector('details.automatic-generation-settings')?.hasAttribute('open')).toBe(false);
  });
  it("keeps keyboard focus in the new summary when its empty-state action is replaced", async () => {
    mockRequests(op=>op==="get"?Promise.resolve({...detail,notes:null}):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
    const generate=screen.getByRole("button",{name:"회의록 만들기"});generate.focus();fireEvent.click(generate);
    const body=await screen.findByRole("region",{name:"회의록 본문"});
    await waitFor(()=>expect(document.activeElement).toBe(body));
    expect(screen.queryByRole("button",{name:"회의록 만들기"})).toBeNull();
    expect(screen.getByRole("button",{name:"원문 전사 보기 (1)"})).toBeTruthy();
  });
  it("opens saved notes, generates, edits and copies the successfully saved text", async () => {
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await open();
    regenerate();
    await screen.findByText((_text, element) => element?.tagName === "P" && element.textContent === "새 회의록 [C000001]");
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "generate", meeting_id: detail.id, style: "topics", language: "ko" } });
    fireEvent.click(screen.getByRole("button", { name: "수정" }));
    fireEvent.change(screen.getByRole("textbox", { name: "회의록 수정" }), { target: { value: "수정한 회의록" } });
    fireEvent.click(screen.getByRole("button", { name: "수정 저장" }));
    await screen.findByText("수정한 회의록");
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "save_notes", meeting_id: detail.id, notes: "수정한 회의록" } });
    fireEvent.click(await screen.findByRole("button", { name: "복사" }));
    await screen.findByRole("button", { name: "복사됨" });
    expect(bridge.invoke).toHaveBeenCalledWith("copy_notes", { text: "수정한 회의록" });
  });
  it("disables generation during a live meeting and shows transcript evidence", async () => {
    render(<MeetingLibrary active onClose={vi.fn()} />);
    await open();
    const generate = screen.getByRole("button", { name: "다시 정리" }) as HTMLButtonElement;
    expect(generate.disabled).toBe(true);
    fireEvent.click(generate);
    expect(bridge.invoke.mock.calls.some(([, args]) => args?.request?.op === "generate")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /원문 전사 보기/ }));
    expect(screen.getByLabelText("자막 C000001").querySelector('[role="img"][aria-label="마이크"]')).toBeTruthy();
    expect(screen.getByText("금요일에 다시 확인합시다.")).toBeTruthy();
  });
  it("ignores an older search response arriving after a newer response", async () => {
    const older = deferred<MeetingDetail[]>(), newer = deferred<MeetingDetail[]>();
    mockRequests((op, value) => op === "list" && value.query === "먼저" ? older.promise : op === "list" && value.query === "나중" ? newer.promise : undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await screen.findByRole("button", { name: /제품 회의/ });
    fireEvent.change(screen.getByRole("textbox", { name: "회의록 검색" }), { target: { value: "먼저" } });
    fireEvent.change(screen.getByRole("textbox", { name: "회의록 검색" }), { target: { value: "나중" } });
    await act(async () => newer.resolve([{ ...detail, title: "최신 검색 결과" }]));
    await screen.findByRole("button", { name: /최신 검색 결과/ });
    await act(async () => older.resolve([{ ...detail, title: "오래된 검색 결과" }]));
    expect(screen.queryByRole("button", { name: /오래된 검색 결과/ })).toBeNull();
    expect(screen.getByRole("button", { name: /최신 검색 결과/ })).toBeTruthy();
  });
  it("preserves the previous notes if generation fails and allows a retry", async () => {
    const generate = deferred<MeetingDetail>();
    mockRequests((op) => op === "generate" ? generate.promise : undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await open();
    regenerate();
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === "기존 정리본 [C000001]")).toBeTruthy();
    await act(async () => generate.reject(new Error("모델을 불러오지 못했습니다.")));
    expect(screen.getByRole("alert").textContent).toContain("모델을 불러오지 못했습니다.");
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === "기존 정리본 [C000001]")).toBeTruthy();
    expect((screen.getByRole("button", { name: "다시 정리" }) as HTMLButtonElement).disabled).toBe(false);
  });
  it("keeps generation visible, cancels and waits for the original promise before unlocking", async () => {
    const generate = deferred<MeetingDetail>();
    const close = vi.fn();
    mockRequests((op) => op === "generate" ? generate.promise : undefined);
    render(<MeetingLibrary active={false} onClose={close} />);
    await open();
    regenerate();
    expect((screen.getByRole("button", { name: "회의록 목록으로" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "회의록 닫기" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(close).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "정리 취소" }));
    await screen.findByRole("button", { name: "취소 중…" });
    expect(bridge.invoke).toHaveBeenCalledWith("cancel_notes");
    expect((screen.getByRole("button", { name: "회의록 닫기" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => generate.reject(new Error("회의록 정리를 취소했습니다.")));
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === "기존 정리본 [C000001]")).toBeTruthy();
    expect((screen.getByRole("button", { name: "회의록 닫기" }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "회의록 닫기" }));
    expect(close).toHaveBeenCalledOnce();
  });
  it("asks before replacing saved edits and keeps them when the replacement is declined", async () => {
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await open();
    fireEvent.click(screen.getByRole("button", { name: "다시 정리" }));
    expect(screen.getByRole("alert").textContent).toContain("직접 수정한 내용");
    expect(bridge.invoke.mock.calls.some(([, args]) => args?.request?.op === "generate")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "기존 정리 유지" }));
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === "기존 정리본 [C000001]")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "새로 정리" })).toBeNull();
  });
  it("refreshes a selected recording after capture ends and enables generation", async () => {
    let ended = false;
    mockRequests((op) => op === "get" ? Promise.resolve({ ...detail, status: ended ? "completed" : "recording" }) : undefined);
    const view = render(<MeetingLibrary active onClose={vi.fn()} />);
    await open();
    expect((screen.getByRole("button", { name: "다시 정리" }) as HTMLButtonElement).disabled).toBe(true);
    ended = true;
    view.rerender(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await waitFor(() => expect((screen.getByRole("button", { name: "다시 정리" }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === "기존 정리본 [C000001]")).toBeTruthy();
  });
  it("ignores a recording refresh that resolves after navigating to another meeting", async () => {
    const late = deferred<MeetingDetail>();
    const other = { ...detail, id: "session-b", title: "다른 회의", notes: "다른 회의 정리" };
    let recordingCalls = 0;
    mockRequests((op, value) => {
      if (op === "list") return Promise.resolve([detail, other]);
      if (op === "get" && value.meeting_id === detail.id) return ++recordingCalls === 1 ? Promise.resolve({ ...detail, status: "recording" }) : late.promise;
      if (op === "get") return Promise.resolve(other);
    });
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await open();
    fireEvent.click(screen.getByRole("button", { name: "회의록 목록으로" }));
    fireEvent.click(await screen.findByRole("button", { name: /다른 회의/ }));
    await screen.findByText("다른 회의 정리");
    await act(async () => late.resolve({ ...detail, notes: "이전 회의 응답" }));
    expect(screen.getByText("다른 회의 정리")).toBeTruthy();
    expect(screen.queryByText("이전 회의 응답")).toBeNull();
  });
  it("guards unsaved edits and moves a meeting to recoverable trash", async () => {
    const close = vi.fn();
    render(<MeetingLibrary active={false} onClose={close} />);
    await open();
    fireEvent.click(screen.getByRole("button", { name: "수정" }));
    fireEvent.change(screen.getByRole("textbox", { name: "회의록 수정" }), { target: { value: "미저장" } });
    fireEvent.click(screen.getByRole("button", { name: "회의록 닫기" }));
    expect(close).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "계속 수정" }));
    expect((screen.getByRole("textbox", { name: "회의록 수정" }) as HTMLTextAreaElement).value).toBe("미저장");
    fireEvent.click(screen.getByRole("button", { name: "취소" }));
    fireEvent.click(screen.getByRole("button", { name: "수정 내용 버리기" }));
    fireEvent.click(screen.getByRole("button", { name: "휴지통으로 이동" }));
    expect(bridge.invoke.mock.calls.some(([, args]) => args?.request?.op === "delete")).toBe(false);
    await waitFor(() => expect(screen.getByRole("heading", { name: "보관함" })).toBeTruthy());
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "trash", meeting_id: detail.id } });
  });
  it("shows initial load failures and retries without claiming there are no records", async () => {
    let fails=true;mockRequests(op=>op==="list"&&fails?(fails=false,Promise.reject(new Error("서버 연결 끊김"))):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await screen.findByText("서버 연결 끊김");
    expect(screen.queryByText("저장된 회의가 없습니다.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "다시 불러오기" }));
    await screen.findByRole("button", { name: /제품 회의/ });
  });
  it("traps focus and honors unsaved edits when Escape closes the library", async () => {
    const close = vi.fn();
    render(<MeetingLibrary active={false} onClose={close} />);
    await open();
    fireEvent.click(screen.getByRole("button", { name: "수정" }));
    fireEvent.change(screen.getByRole("textbox", { name: "회의록 수정" }), { target: { value: "미저장" } });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(close).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "수정 내용 버리기" }));
    expect(close).toHaveBeenCalledOnce();
    const last = screen.getByRole("button", { name: "휴지통으로 이동" });
    last.focus(); fireEvent.keyDown(last, { key: "Tab" });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "회의록 목록으로" }));
  });
  it("returns to an explicit opener even when WebKit has already blurred an inert background",async()=>{
    const opener=document.createElement("button");document.body.append(opener);
    const view=render(<MeetingLibrary active={false} onClose={vi.fn()} returnFocus={opener}/>);
    await screen.findByRole("button",{name:/제품 회의/});view.unmount();
    await act(async()=>{await Promise.resolve();});expect(document.activeElement).toBe(opener);opener.remove();
  });
  it("focuses search, traps Tab and restores the opener after unmount", async () => {
    const opener = document.createElement("button");
    opener.textContent = "보관함 열기";
    document.body.append(opener);
    opener.focus();
    const view = render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "회의록 검색" }));
    await screen.findByRole("button", { name: /제품 회의/ });
    const last = screen.getByRole("button", { name: "목록에서 휴지통으로 이동" });
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "회의록 닫기" }));
    view.unmount();
    await act(async () => { await Promise.resolve(); });
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });

  it("sends the selected topic format and English language without changing stored Markdown", async () => {
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await open();
    fireEvent.change(screen.getByRole("combobox", { name: "회의록 작성 언어" }), { target: { value: "en" } });
    regenerate();
    await screen.findByText((_text, element) => element?.tagName === "P" && element.textContent === "새 회의록 [C000001]");
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "generate", meeting_id: detail.id, style: "topics", language: "en" } });
    fireEvent.click(await screen.findByRole("button", { name: "복사" }));
    await act(async () => {});
    expect(bridge.invoke).toHaveBeenCalledWith("copy_notes", { text: "새 회의록 [C000001]" });
  });
  it("opens caption references and screenshot evidence, fetches thumbnails before full images, then confirms deletion", async () => {
    const snapshot = { id: "S000001", capture_id: "capture-1", captured_at: detail.started_at + 20, elapsed_ms: 20000, app_name: "Microsoft Teams", window_title: "공유 프레젠테이션", ocr_text: "Vertica integration next week", width: 1440, height: 900 };
    const withScreens = { ...detail, notes: "## 통합 계획\n- 다음 주 시작 [C000001] [S000001]", snapshots: [snapshot] };
    mockRequests((op, value) => op === "get" ? Promise.resolve(withScreens) : op === "get_snapshot" ? Promise.resolve({ ...snapshot, jpeg_base64: value.thumbnail ? "thumbnail" : "fullimage" }) : undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()} />);
    await open();
    await screen.findByAltText(/캡처 미리보기/);
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "get_snapshot", meeting_id: detail.id, snapshot_id: snapshot.id, thumbnail: true } });
    expect(bridge.invoke.mock.calls.some(([, args]) => args?.request?.op === "get_snapshot" && !args.request.thumbnail)).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "근거 C000001" }));
    expect(screen.getByLabelText("자막 C000001")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "근거 S000001" }));
    await screen.findByAltText("Microsoft Teams 공유 화면 S000001");
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "get_snapshot", meeting_id: detail.id, snapshot_id: snapshot.id } });
    fireEvent.click(screen.getByRole("button", { name: "캡처 삭제" }));
    expect(bridge.invoke.mock.calls.some(([, args]) => args?.request?.op === "delete_snapshot")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "이 화면 삭제" }));
    await screen.findByText(/저장된 화면이 없습니다/);
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", { request: { op: "delete_snapshot", meeting_id: detail.id, snapshot_id: snapshot.id } });
  });
  it("focuses opened screen evidence and returns to its exact citation without closing the library",async()=>{
    const snapshot={id:"S000001",capture_id:"c",captured_at:detail.started_at,elapsed_ms:1000,app_name:"Teams",window_title:"공유",ocr_text:"화면 근거",width:2560,height:1600};
    mockRequests((op,value)=>op==="get"?Promise.resolve({...detail,notes:"자료 [S000001]",snapshots:[snapshot]}):op==="get_snapshot"?Promise.resolve({...snapshot,jpeg_base64:"img"}):undefined);
    const close=vi.fn();render(<MeetingLibrary active={false} onClose={close}/>);await open();
    const citation=screen.getByRole("button",{name:"근거 S000001"});fireEvent.click(citation);await screen.findByAltText("Teams 공유 화면 S000001");
    expect(document.activeElement).toBe(screen.getByRole("button",{name:"캡처 화면 닫기"}));
    fireEvent.click(screen.getByRole("button",{name:"이미지 원본 크기"}));expect((screen.getByRole("img",{name:"Teams 공유 화면 S000001"}) as HTMLImageElement).style.width).toBe("2560px");
    fireEvent.keyDown(screen.getByRole("region",{name:"이미지 이동 영역"}),{key:"Escape"});
    await waitFor(()=>expect(document.activeElement).toBe(citation));expect(close).not.toHaveBeenCalled();expect(screen.queryByAltText("Teams 공유 화면 S000001")).toBeNull();
    expect(bridge.invoke.mock.calls.filter(([,args])=>args?.request?.op==="get_snapshot"&&!args.request.thumbnail)).toHaveLength(1);
  });
  it("does not move focus away from another control when a slow screen finishes loading",async()=>{
    const snapshot={id:"S000001",capture_id:"c",captured_at:detail.started_at,elapsed_ms:1000,app_name:"Teams",window_title:"공유",ocr_text:"画面",width:100,height:100};
    const pending=deferred<unknown>();mockRequests((op,value)=>op==="get"?Promise.resolve({...detail,snapshots:[snapshot]}):op==="get_snapshot"?value.thumbnail?Promise.resolve({...snapshot,jpeg_base64:"thumb"}):pending.promise:undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();fireEvent.click(screen.getByRole("button",{name:"화면 S000001 0:01 Teams"}));
    const back=screen.getByRole("button",{name:"회의록 목록으로"});back.focus();await act(async()=>pending.resolve({...snapshot,jpeg_base64:"image"}));
    expect(document.activeElement).toBe(back);expect(screen.getByRole("img",{name:"Teams 공유 화면 S000001"})).toBeTruthy();
  });
  it("rejects a mismatched screen, focuses a retried image, and returns to the original thumbnail",async()=>{
    const snapshot={id:"S000001",capture_id:"c",captured_at:detail.started_at,elapsed_ms:1000,app_name:"Teams",window_title:"공유",ocr_text:"내용",width:100,height:100};let tries=0;
    mockRequests((op,value)=>op==="get"?Promise.resolve({...detail,snapshots:[snapshot]}):op==="get_snapshot"?Promise.resolve({...snapshot,id:value.thumbnail?"S000001":++tries===1?"S000099":"S000001",jpeg_base64:"image"}):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();const thumb=screen.getByRole("button",{name:"화면 S000001 0:01 Teams"});fireEvent.click(thumb);
    await screen.findByText("요청한 화면과 다른 이미지입니다.");expect(screen.queryByRole("region",{name:"이미지 이동 영역"})).toBeNull();
    fireEvent.click(screen.getByRole("button",{name:"화면 다시 불러오기"}));await screen.findByAltText("Teams 공유 화면 S000001");expect(document.activeElement).toBe(screen.getByRole("button",{name:"캡처 화면 닫기"}));
    fireEvent.click(screen.getByRole("button",{name:"캡처 화면 닫기"}));await waitFor(()=>expect(document.activeElement).toBe(thumb));
  });
  it("keeps notes through a screenshot fetch failure and retries only that image", async () => {
    const snapshot = { id: "S000001", capture_id: "capture-1", captured_at: detail.started_at, elapsed_ms: 1000, app_name: "Webex", window_title: "공유", ocr_text: "화면 글자", width: 100, height: 100 };
    let failed = false;
    mockRequests((op, value) => {
      if (op === "get") return Promise.resolve({ ...detail, snapshots: [snapshot] });
      if (op === "get_snapshot" && value.thumbnail) return Promise.resolve({ ...snapshot, jpeg_base64: "thumbnail" });
      if (op === "get_snapshot") { if (!failed) { failed = true; return Promise.reject(new Error("이미지 요청 실패")); } return Promise.resolve({ ...snapshot, jpeg_base64: "full" }); }
    });
    render(<MeetingLibrary active={false} onClose={vi.fn()} />); await open();
    fireEvent.click(screen.getByRole("button", { name: "화면 S000001 0:01 Webex" }));
    await screen.findByText("이미지 요청 실패");
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === "기존 정리본 [C000001]")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "화면 다시 불러오기" }));
    await screen.findByAltText("Webex 공유 화면 S000001");
  });
  it("never displays a late screenshot belonging to a previous meeting", async () => {
    const snapshot = { id: "S000001", capture_id: "capture-1", captured_at: detail.started_at, elapsed_ms: 1000, app_name: "Slack", window_title: "공유", ocr_text: "다른 회의에 보이면 안 됨", width: 100, height: 100 };
    const late = deferred<unknown>();
    const other = { ...detail, id: "session-b", title: "다른 회의", notes: "다른 회의 정리", snapshots: [] };
    mockRequests((op, value) => {
      if (op === "list") return Promise.resolve([detail, other]);
      if (op === "get") return Promise.resolve(value.meeting_id === detail.id ? { ...detail, snapshots: [snapshot] } : other);
      if (op === "get_snapshot") return value.thumbnail ? Promise.resolve({ ...snapshot, jpeg_base64: "thumb" }) : late.promise;
    });
    render(<MeetingLibrary active={false} onClose={vi.fn()} />); await open();
    fireEvent.click(screen.getByRole("button", { name: "화면 S000001 0:01 Slack" }));
    await screen.findByText(/화면 \[S000001\] 불러오는 중/);
    fireEvent.click(screen.getByRole("button", { name: "회의록 목록으로" }));
    fireEvent.click(await screen.findByRole("button", { name: /다른 회의/ }));
    await screen.findByText("다른 회의 정리");
    await act(async () => late.resolve({ ...snapshot, jpeg_base64: "late" }));
    expect(screen.queryByAltText("Slack 공유 화면 S000001")).toBeNull();
    expect(screen.queryByText("다른 회의에 보이면 안 됨")).toBeNull();
  });
  it("paginates thumbnails to twelve at a time and cannot delete images while a meeting is active", async () => {
    const snapshots = Array.from({ length: 15 }, (_, index) => ({ id: `S${String(index + 1).padStart(6, "0")}`, capture_id: `capture-${index}`, captured_at: detail.started_at, elapsed_ms: index * 1000, app_name: "Teams", window_title: "공유", ocr_text: "", width: 100, height: 100 }));
    mockRequests((op, value) => {
      if (op === "get") return Promise.resolve({ ...detail, snapshots });
      if (op === "get_snapshot") return Promise.resolve({ ...snapshots.find((item) => item.id === value.snapshot_id), jpeg_base64: "img" });
    });
    render(<MeetingLibrary active onClose={vi.fn()} />); await open();
    await waitFor(() => expect(screen.getAllByAltText(/캡처 미리보기/)).toHaveLength(12));
    expect(screen.queryByRole("button", { name: /화면 S000013/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "다음 화면" }));
    await screen.findByRole("button", { name: /화면 S000013/ });
    fireEvent.click(screen.getByRole("button", { name: /화면 S000013/ }));
    await screen.findByAltText("Teams 공유 화면 S000013");
    expect((screen.getByRole("button", { name: "캡처 삭제" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("blocks opening another image or reference while deletion is pending and unlocks after completion", async () => {
    const first = { id: "S000001", capture_id: "capture-1", captured_at: detail.started_at, elapsed_ms: 1000, app_name: "Teams", window_title: "첫 화면", ocr_text: "첫 글자", width: 100, height: 100 };
    const second = { ...first, id: "S000002", capture_id: "capture-2", window_title: "두 번째 화면" };
    const deletion = deferred<unknown>();
    let deleted = false;
    mockRequests((op, value) => {
      if (op === "get") return Promise.resolve({ ...detail, notes: "화면 근거 [S000002]", snapshots: deleted ? [second] : [first, second] });
      if (op === "get_snapshot") return Promise.resolve({ ...(value.snapshot_id === first.id ? first : second), jpeg_base64: "img" });
      if (op === "delete_snapshot") return deletion.promise;
    });
    render(<MeetingLibrary active={false} onClose={vi.fn()} />); await open();
    fireEvent.click(screen.getByRole("button", { name: "화면 S000001 0:01 Teams" }));
    await screen.findByAltText("Teams 공유 화면 S000001");
    fireEvent.click(screen.getByRole("button", { name: "캡처 삭제" }));
    fireEvent.click(screen.getByRole("button", { name: "이 화면 삭제" }));
    const other = screen.getByRole("button", { name: "화면 S000002 0:01 Teams" }) as HTMLButtonElement;
    expect(other.disabled).toBe(true);
    fireEvent.click(other);
    fireEvent.click(screen.getByRole("button", { name: "근거 S000002" }));
    expect(bridge.invoke.mock.calls.some(([, args]) => args?.request?.op === "get_snapshot" && args.request.snapshot_id === second.id && !args.request.thumbnail)).toBe(false);
    deleted = true;
    await act(async () => deletion.resolve({ ok: true }));
    await waitFor(() => expect(screen.queryByAltText("Teams 공유 화면 S000001")).toBeNull());
    await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole("button",{name:"근거 S000002"})));
    fireEvent.click(screen.getByRole("button", { name: "화면 S000002 0:01 Teams" }));
    await screen.findByAltText("Teams 공유 화면 S000002");
    expect((screen.getByRole("button", { name: "캡처 화면 닫기" }) as HTMLButtonElement).disabled).toBe(false);
  });
  it("focuses the next remaining thumbnail after deleting the image that supplied the opener",async()=>{
    const first={id:"S000001",capture_id:"one",captured_at:detail.started_at,elapsed_ms:1000,app_name:"Teams",window_title:"첫 화면",ocr_text:"첫 글자",width:100,height:100},second={...first,id:"S000002",capture_id:"two"};let deleted=false;
    mockRequests((op,value)=>op==="get"?Promise.resolve({...detail,snapshots:deleted?[second]:[first,second]}):op==="get_snapshot"?Promise.resolve({...first,id:value.snapshot_id,jpeg_base64:"image"}):op==="delete_snapshot"?(deleted=true,Promise.resolve({ok:true})):undefined);
    render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();fireEvent.click(screen.getByRole("button",{name:"화면 S000001 0:01 Teams"}));await screen.findByAltText("Teams 공유 화면 S000001");
    fireEvent.click(screen.getByRole("button",{name:"캡처 삭제"}));fireEvent.click(screen.getByRole("button",{name:"이 화면 삭제"}));
    await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole("button",{name:"화면 S000002 0:01 Teams"})));expect(screen.queryByAltText("Teams 공유 화면 S000001")).toBeNull();
  });
  it("shows a deleted evidence notice immediately and refreshes notices without discarding notes being edited", async () => {
    const snapshot = { id: "S000001", capture_id: "capture-1", captured_at: detail.started_at, elapsed_ms: 1000, app_name: "Teams", window_title: "근거 화면", ocr_text: "근거", width: 100, height: 100 };
    const refreshed = deferred<MeetingDetail>();
    const notice = "정리본이 인용한 화면 [S000001]이 삭제되었습니다. 해당 근거를 다시 확인해 주세요.";
    const originalNotes = "직접 수정한 정리본 [S000001]";
    let gets = 0;
    mockRequests((op) => {
      if (op === "get") return ++gets === 1 ? Promise.resolve({ ...detail, notes: originalNotes, snapshots: [snapshot] }) : refreshed.promise;
      if (op === "get_snapshot") return Promise.resolve({ ...snapshot, jpeg_base64: "img" });
    });
    render(<MeetingLibrary active={false} onClose={vi.fn()} />); await open();
    fireEvent.click(screen.getByRole("button", { name: "화면 S000001 0:01 Teams" }));
    await screen.findByAltText("Teams 공유 화면 S000001");
    fireEvent.click(screen.getByRole("button", { name: "캡처 삭제" }));
    fireEvent.click(screen.getByRole("button", { name: "이 화면 삭제" }));
    await screen.findByText(notice);
    fireEvent.click(screen.getByRole("button", { name: "수정" }));
    fireEvent.change(screen.getByRole("textbox", { name: "회의록 수정" }), { target: { value: "아직 저장하지 않은 수정" } });
    await act(async () => refreshed.resolve({ ...detail, notes: "서버의 오래된 정리", snapshots: [], notices: [notice, "화면 근거 알림 갱신됨"] }));
    expect(screen.getByText("화면 근거 알림 갱신됨")).toBeTruthy();
    expect((screen.getByRole("textbox", { name: "회의록 수정" }) as HTMLTextAreaElement).value).toBe("아직 저장하지 않은 수정");
    fireEvent.click(screen.getByRole("button", { name: "취소" }));
    fireEvent.click(screen.getByRole("button", { name: "수정 내용 버리기" }));
    expect(screen.getByText((_text, element) => element?.tagName === "P" && element.textContent === originalNotes)).toBeTruthy();
    expect(screen.queryByText("서버의 오래된 정리")).toBeNull();
  });

});

it("clears the local recovery memo only after permanent deletion is acknowledged",async()=>{
 mockRequests(op=>op==="get"?Promise.resolve({...detail,trashed_at:1792000700}):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 localStorage.setItem(`yeoul-memo-recovery:${detail.id}`,"unsaved private memo");
 fireEvent.click(screen.getByRole("button",{name:"영구 삭제"}));
 fireEvent.click(screen.getByRole("button",{name:"이 회의 영구 삭제"}));
 await waitFor(()=>expect(localStorage.getItem(`yeoul-memo-recovery:${detail.id}`)).toBeNull());
});

it("opens and focuses the matched transcript after the detail DOM is committed",async()=>{
 mockRequests(op=>op==="list"?Promise.resolve([{...detail,match:{kind:"transcript",reference:"C000001",snippet:"금요일에 다시 확인합시다."}}]):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 const target=await screen.findByLabelText("자막 C000001");await waitFor(()=>expect(document.activeElement).toBe(target));
 expect(target.textContent).toContain("금요일에 다시 확인합시다.");
});

it("returns a restored meeting to the active collection with an acknowledgement",async()=>{
 mockRequests(op=>op==="get"?Promise.resolve({...detail,trashed_at:1792000700}):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 fireEvent.click(screen.getByRole("button",{name:"회의 복원"}));
 await screen.findByText("회의를 복원했습니다.");
 expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"restore_trash",meeting_id:detail.id}});
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"list",query:"",filters:{trash:false}}}));
});

it("distinguishes an empty trash from having no saved meetings",async()=>{
 mockRequests(op=>op==="list"?Promise.resolve([]):undefined);render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 fireEvent.click(await screen.findByRole("button",{name:"휴지통 (0)"}));await screen.findByText("휴지통이 비었습니다.");
 expect(screen.queryByText("저장된 회의가 없습니다.")).toBeNull();
});

it("merges independent replies without rolling back newer notes, metadata or final translations",()=>{
 const latest={...detail,title:"latest title",notes:"latest notes",notes_revision:3,metadata_revision:2,note_sources:{N000001:"latest memo"},captions:[{...detail.captions[0],status:"ok",translation:"final translation"}]};
 const stale={...detail,notes_revision:2,metadata_revision:1,captions:[{...detail.captions[0],status:"translation_pending",translation:""}]};
 const merged=mergeMeetingDetail(latest,stale);
 expect(merged.notes).toBe("latest notes");expect(merged.title).toBe("latest title");expect(merged.note_sources).toEqual({N000001:"latest memo"});expect(merged.captions[0].translation).toBe("final translation");
});

it('preserves a preparation draft and returns focus to its citation after viewing source evidence',async()=>{
 localStorage.clear();const plan={id:'p',title:'다음 검토',agenda:'확인 사항',language:'ko',scheduled_at:null,related_meeting_ids:[detail.id],related_meetings:[{id:detail.id,title:detail.title,unavailable:false,started_at:1}],revision:2,created_at:1,updated_at:2,archived:false,started_meeting_id:null,notice:'',brief_stale:false,sources_unavailable:false,brief:{found:true,generated_at:2,input_snapshot:{},items:[{text:'금요일 재확인',sources:[{id:'E000001',meeting_id:detail.id,meeting_title:detail.title,kind:'transcript',reference:'C000001',quote:'금요일에 다시 확인합시다.',language:'ko'}]}]}};
 mockRequests(op=>op==='preparations'?Promise.resolve({items:[plan],next_cursor:null}):op==='get_preparation'?Promise.resolve(plan):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);fireEvent.click(screen.getByRole('button',{name:'회의 준비'}));fireEvent.click(await screen.findByRole('button',{name:/다음 검토.*예정 일시 없음/}));
 const agenda=await screen.findByRole('textbox',{name:'이번 회의 아젠다'});fireEvent.change(agenda,{target:{value:'돌아와서 계속 편집'}});
 const citation=screen.getByRole('button',{name:'제품 회의 · C000001'});citation.focus();fireEvent.click(citation);await screen.findByRole('heading',{name:'제품 회의'});
 fireEvent.click(screen.getByRole('button',{name:'회의록 목록으로'}));await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole("button",{name:"제품 회의 · C000001"})));expect(screen.getByRole('textbox',{name:'이번 회의 아젠다'})).toBe(agenda);expect((agenda as HTMLTextAreaElement).value).toBe('돌아와서 계속 편집');localStorage.clear();
});

it("accepts deliberate source erasure and rejects a late pre-erasure detail",()=>{
 const erased={...detail,caption_count:0,captions:[],transcript_storage:{deleted_at:1000,erased_through_ordinal:0}};
 expect(mergeMeetingDetail(detail,erased).captions).toEqual([]);
 expect(mergeMeetingDetail(erased,detail).captions).toEqual([]);
 expect(mergeMeetingDetail(erased,detail).transcript_storage).toEqual(erased.transcript_storage);
});
it("refreshes erased source on reader return while preserving edited notes",async()=>{
 let erased=false;
 mockRequests(op=>op==="retention_touch"?Promise.resolve({source_version:erased?"two":"one",retired_session_ids:[]}):op==="get"?Promise.resolve(erased?{...detail,caption_count:0,captions:[],transcript_storage:{deleted_at:1000,erased_through_ordinal:0}}:detail):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 fireEvent.click(screen.getByRole("button",{name:"수정"}));
 const editor=screen.getByRole("textbox",{name:"회의록 수정"});fireEvent.change(editor,{target:{value:"KEEP UNSAVED NOTES"}});
 erased=true;fireEvent.focus(window);
 await screen.findByRole("button",{name:"원문 전사 보기 (0)"});
 expect((editor as HTMLTextAreaElement).value).toBe("KEEP UNSAVED NOTES");expect(screen.getByRole("textbox",{name:"회의록 수정"})).toBe(editor);
});
it('does not restore source from an old detail reply arriving after reader refresh',async()=>{
 const old=deferred<MeetingDetail>();let gets=0,erased=false;
 mockRequests(op=>op==='retention_touch'?Promise.resolve({source_version:erased?'two':'one',retired_session_ids:[]}):op==='get'?(++gets===1?old.promise:Promise.resolve({...detail,caption_count:0,captions:[],transcript_storage:{deleted_at:1000,erased_through_ordinal:0}})):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 fireEvent.click(await screen.findByRole('button',{name:/제품 회의.*자막/}));await waitFor(()=>expect(gets).toBe(1));erased=true;fireEvent.focus(window);
 await screen.findByRole('button',{name:'원문 전사 보기 (0)'});await act(async()=>old.resolve(detail));
 expect(screen.getByRole('button',{name:'원문 전사 보기 (0)'})).toBeTruthy();expect(screen.queryByRole('button',{name:'원문 전사 보기 (1)'})).toBeNull();
});
it('evicts retired source immediately while a fresh detail is still pending',async()=>{
 const refreshed=deferred<MeetingDetail>();let erased=false,gets=0;
 const full={...detail,captions:[{...detail.captions[0],key:'known:spoken'}]};
 mockRequests((op,value)=>op==='retention_touch'?Promise.resolve({source_version:erased?'two':'one',retired_session_ids:erased&&(value.session_ids as string[])?.includes('known')?['known']:[]}):op==='get'?(++gets===1?Promise.resolve(full):refreshed.promise):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();fireEvent.click(screen.getByRole('button',{name:'원문 전사 보기 (1)'}));expect(screen.getByLabelText('자막 C000001')).toBeTruthy();
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retention_touch',session_ids:['known'],caption_keys:['known:spoken']}}));erased=true;fireEvent.focus(window);
 await waitFor(()=>expect(screen.queryByLabelText('자막 C000001')).toBeNull());expect(screen.getByText('기한이 지난 전사를 정리했습니다. 작성 중인 내용은 유지됩니다.').getAttribute('role')).toBe('status');expect((screen.getByRole('button',{name:'근거 C000001 · 사용할 수 없음'}) as HTMLButtonElement).disabled).toBe(true);
 await act(async()=>refreshed.resolve({...full,caption_count:0,captions:[],transcript_storage:{deleted_at:1000,erased_through_ordinal:0}}));expect(screen.queryByLabelText('자막 C000001')).toBeNull();
});
it('accepts partial erasure and rejects pre-erasure replies without removing retained captions',()=>{
 const second={...detail.captions[0],id:'C000002',key:'saved:keep',text:'KEEP SOURCE'};
 const original={...detail,caption_count:2,captions:[detail.captions[0],second]};
 const partial={...detail,caption_count:1,captions:[second],transcript_storage:{deleted_at:100,erased_through_ordinal:-1,revision:1}};
 expect(mergeMeetingDetail(original,partial).captions).toEqual([second]);expect(mergeMeetingDetail(partial,original).captions).toEqual([second]);
});

it('keeps the original citation/deletion group while showing separately paired speaker parts',async()=>{
 const parts=[{index:0,text:'Yes.',translation:'네.',start_sample:0,end_sample:4000,speaker_id:1,speaker_status:'matched',status:'ok'},{index:1,text:' Next week.',translation:'다음 주에요.',start_sample:6000,end_sample:14000,speaker_id:9,speaker_status:'matched',status:'ok'}];
 mockRequests(op=>op==='get'?Promise.resolve({...detail,captions:[{...detail.captions[0],key:'session:u',text:'Yes. Next week.',parts}]}):undefined);
 render(<MeetingLibrary onClose={()=>{}} active={false}/>);await open();fireEvent.click(screen.getByRole('button',{name:/전사.*보기/}));
 expect(document.querySelectorAll('.library-caption')).toHaveLength(1);expect(document.querySelectorAll('.library-caption-part')).toHaveLength(2);expect(document.querySelectorAll('.library-caption-part')[1].textContent).toContain('다음 주에요.');expect(screen.getByRole('img',{name:'화자 9'})).toBeTruthy();
});
it('keeps speaker annotations and shows the whole translation once below all spans',async()=>{
 const parts=[{index:0,text:'Yes.',translation:'',start_sample:0,end_sample:4000,speaker_id:1,speaker_status:'matched',status:'ok',translation_scope:'caption'},{index:1,text:' Next week.',translation:'',start_sample:6000,end_sample:14000,speaker_id:9,speaker_status:'matched',status:'ok',translation_scope:'caption'}];
 mockRequests(op=>op==='get'?Promise.resolve({...detail,captions:[{...detail.captions[0],key:'session:u',text:'Yes. Next week.',translation:'전체 문장 번역',parts}]}):undefined);
 render(<MeetingLibrary onClose={()=>{}} active={false}/>);await open();fireEvent.click(screen.getByRole('button',{name:/전사.*보기/}));
 expect(document.querySelectorAll('.library-caption-part')).toHaveLength(2);expect(screen.getAllByText('전체 문장 번역')).toHaveLength(1);
 expect(screen.getByRole('img',{name:'화자 9'})).toBeTruthy();
});
it('synchronizes real audio-first playback by session and clears transcript evidence in gaps',async()=>{
 const pause=vi.spyOn(HTMLMediaElement.prototype,'pause').mockImplementation(()=>{}),previousCreate=URL.createObjectURL,previousRevoke=URL.revokeObjectURL;
 URL.createObjectURL=vi.fn(()=>'blob:timeline');URL.revokeObjectURL=vi.fn();
 const caption=(id:string,session_id:string,text:string,start_sample:number,end_sample:number)=>({...detail.captions[0],id,key:`${session_id}:${id}`,session_id,source:'mic' as const,text,start_sample,end_sample});
 const shots=[{id:'S1',session_id:'a',session_sample:0,app_name:'Screen A'},{id:'S2',session_id:'b',session_sample:0,app_name:'Screen B first'},{id:'S3',session_id:'b',session_sample:48000,app_name:'Screen B next'}].map(s=>({...s,capture_id:s.id,captured_at:1,elapsed_ms:0,window_title:'Fixture',ocr_text:'',width:64,height:48}));
 const fixture:MeetingDetail={...detail,notes:null,captions:[caption('C1','a','Connection A words',16000,32000),caption('C2','b','Connection B first words',16000,32000),caption('C3','b','Connection B next words',48000,64000)],caption_count:3,snapshots:shots,recordings:['a','b'].map((session_id,ordinal)=>({id:`${session_id}:mic`,session_id,source:'mic',ordinal,first_sample:0,end_sample:96000,duration_s:6,stored_bytes:192000,missing_s:0,status:'completed'}))};
 mockRequests((op,value)=>{
  if(op==='get')return Promise.resolve(fixture);
  if(op==='get_snapshot')return Promise.resolve({...shots.find(s=>s.id===value.snapshot_id),jpeg_base64:'AA=='});
  if(op==='audio_clip'){const bytes=new Uint8Array(32044);bytes.set([82,73,70,70]);return Promise.resolve({wav_base64:btoa(String.fromCharCode(...bytes)),offset:value.offset,samples:16000});}
  return undefined;
 });
 try {
  const {container}=render(<MeetingLibrary active={false} initialMeetingId={detail.id} onClose={()=>{}}/>);await screen.findByRole('heading',{name:'제품 회의'});
  fireEvent.click(screen.getByRole('button',{name:'마이크 · 연결 2 0:06'}));const audio=await screen.findByLabelText('마이크 원본 음성') as HTMLAudioElement;
  audio.currentTime=1.25;fireEvent.timeUpdate(audio);await screen.findByAltText('Screen B first 선택 구간 화면 미리보기');
  expect(container.querySelector('.timeline-caption')?.textContent).toContain('Connection B first words');expect(container.querySelector('[data-caption-id="C2"]')?.getAttribute('aria-current')).toBe('true');expect(container.querySelector('[data-caption-id="C1"]')?.getAttribute('aria-current')).toBeNull();
  audio.currentTime=2.5;fireEvent.timeUpdate(audio);expect(container.querySelector('.timeline-caption')).toBeNull();expect(container.querySelector('.library-caption[aria-current="true"]')).toBeNull();
  audio.currentTime=3.25;fireEvent.timeUpdate(audio);await screen.findByAltText('Screen B next 선택 구간 화면 미리보기');expect(container.querySelector('.timeline-caption')?.textContent).toContain('Connection B next words');expect(container.querySelector('[data-caption-id="C3"]')?.getAttribute('aria-current')).toBe('true');
  expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'audio_clip',meeting_id:detail.id,track_id:'b:mic',offset:0}});
 }finally{cleanup();pause.mockRestore();URL.createObjectURL=previousCreate;URL.revokeObjectURL=previousRevoke;}
});

describe('paged collection integration',()=>{
 function modern(extra?:(op:string,value:Record<string,unknown>)=>unknown){
  const items=Array.from({length:51},(_,i)=>({...detail,id:`m${i}`,title:i===0?detail.title:`회의 ${i}`}));
  const captions=Array.from({length:51},(_,i)=>({...detail.captions[0],id:`C${String(i+1).padStart(6,'0')}`,text:`원문 ${i+1}`,start_sample:i*16000,end_sample:(i+1)*16000}));
  mockRequests((op,v)=>{
   const result=extra?.(op,v);if(result!==undefined)return result;
   if(op==='capabilities')return Promise.resolve({api_version:2,features:['archive-pages']});
   if(op==='list_page')return Promise.resolve({items:v.cursor?items.slice(50):items.slice(0,50),next_cursor:v.cursor?null:'list-next',source_version:'v1',total:51});
   if(op==='meeting_header')return Promise.resolve({...detail,id:String(v.meeting_id),captions:[],page_state:{source_version:'v1',totals:{captions:51,snapshots:0,review:0,recovered:0}}});
   if(op==='meeting_page')return Promise.resolve({items:v.section==='captions'?(v.reference?captions.slice(50):v.cursor?captions.slice(50):captions.slice(0,50)):[],next_cursor:v.section==='captions'&&!v.cursor&&!v.reference?'caption-next':null,source_version:'v1',total:v.section==='captions'?51:0});
  });return{items,captions};
 }
 it('loads more meetings and transcript rows through the paged transport',async()=>{
  modern();render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole('button',{name:/제품 회의/});expect(screen.queryByRole('button',{name:/회의 50.*자막/})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'회의 더 불러오기'}));await screen.findByRole('button',{name:/회의 50.*자막/});expect(screen.queryByRole('button',{name:'회의 더 불러오기'})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:/제품 회의/}));await screen.findByRole('heading',{name:'제품 회의'});fireEvent.click(screen.getByRole('button',{name:'원문 전사 보기 (51)'}));
  await screen.findByText('원문 50');expect(screen.queryByText('원문 51')).toBeNull();fireEvent.click(screen.getByRole('button',{name:'원문 전사 더 불러오기'}));await screen.findByText('원문 51');
  expect(bridge.invoke.mock.calls.some(([,a])=>['list','get'].includes(a?.request?.op))).toBe(false);
 });
 it('preserves loaded pages and focused favorite control after a quick update',async()=>{
  const {items}=modern((op,v)=>{
   if(op!=='update_metadata')return;
   const item=items.find(item=>item.id===v.meeting_id)!;Object.assign(item,{favorite:true,metadata_revision:1});return Promise.resolve(item);
  });
  const view=render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole('button',{name:/제품 회의/});
  fireEvent.click(screen.getByRole('button',{name:'회의 더 불러오기'}));await screen.findByRole('button',{name:/회의 50.*자막/});
  const row=view.container.querySelector<HTMLElement>(`[data-meeting-id="${items[50].id}"]`)!;
  const favorite=within(row).getByRole('button',{name:'즐겨찾기 추가'});favorite.focus();fireEvent.click(favorite);
  await within(row).findByRole('button',{name:'즐겨찾기 해제'});
  await waitFor(()=>expect(bridge.invoke.mock.calls.filter(([,args])=>args?.request?.op==='list_page'&&args.request.cursor)).toHaveLength(2));
  expect(screen.getByRole('button',{name:/회의 50.*자막/})).toBeTruthy();expect(document.activeElement).toBe(favorite);
  expect(screen.queryByText('회의 기록을 불러오는 중…')).toBeNull();
 });
 it('does not append a late page from an earlier search',async()=>{
  const slow=deferred<unknown>();modern((op,v)=>op==='list_page'&&v.cursor?slow.promise:op==='list_page'&&v.query==='new'?Promise.resolve({items:[{...detail,id:'filtered',title:'새 검색 결과'}],next_cursor:null,source_version:'v2',total:1}):undefined);
  render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await screen.findByRole('button',{name:/제품 회의/});fireEvent.click(screen.getByRole('button',{name:'회의 더 불러오기'}));fireEvent.change(screen.getByLabelText('회의록 검색'),{target:{value:'new'}});await screen.findByRole('button',{name:/새 검색 결과/});
  await act(async()=>slow.resolve({items:[{...detail,id:'stale',title:'오래된 페이지'}],next_cursor:null,source_version:'v1',total:51}));expect(screen.queryByRole('button',{name:/오래된 페이지/})).toBeNull();
 });
});

it('keeps a note citation to an unloaded page enabled and fetches its exact source',async()=>{
 const late={...detail.captions[0],id:'C000101',text:'뒤쪽 인용 원문',start_sample:100*16000};
 mockRequests((op,v)=>op==='capabilities'?Promise.resolve({api_version:2,features:['archive-pages']}):op==='list_page'?Promise.resolve({items:[detail],next_cursor:null,source_version:'v1',total:1}):op==='meeting_header'?Promise.resolve({...detail,notes:'뒤쪽 근거 [C000101] 삭제됨 [C999999]',captions:[],available_references:['C000101'],page_state:{source_version:'v1',totals:{captions:117,snapshots:0,review:0,recovered:0}}}):op==='meeting_page'?Promise.resolve({items:v.section==='captions'?(v.reference?[late]:detail.captions):[],next_cursor:v.section==='captions'&&!v.reference?'later':null,source_version:'v1',total:v.section==='captions'?117:0}):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();const source=screen.getByRole('button',{name:'근거 C000101'});expect((source as HTMLButtonElement).disabled).toBe(false);expect((screen.getByRole('button',{name:'근거 C999999 · 사용할 수 없음'})as HTMLButtonElement).disabled).toBe(true);
 fireEvent.click(source);await screen.findByText('뒤쪽 인용 원문');expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'meeting_page',meeting_id:detail.id,section:'captions',source_version:'v1',page_size:50,reference:'C000101'}});
});

it('allows a new meeting page while an abandoned meeting page is still pending',async()=>{
 const abandoned=deferred<unknown>();const other={...detail,id:'second',title:'두 번째 회의'};
 mockRequests((op,v)=>{
  if(op==='capabilities')return Promise.resolve({api_version:2,features:['archive-pages']});
  if(op==='list_page')return Promise.resolve({items:[detail,other],next_cursor:null,source_version:'v1',total:2});
  if(op==='meeting_header')return Promise.resolve({...detail,id:v.meeting_id,title:v.meeting_id==='second'?other.title:detail.title,captions:[],page_state:{source_version:'v1',totals:{captions:51,snapshots:0,review:0,recovered:0}}});
  if(op==='meeting_page'){
   if(v.section==='captions'&&v.cursor&&v.meeting_id===detail.id)return abandoned.promise;
   return Promise.resolve({items:v.section==='captions'?(v.cursor?[{...detail.captions[0],id:'C000099',text:'두 번째 회의의 다음 페이지'}]:detail.captions):[],next_cursor:v.section==='captions'&&!v.cursor?'next':null,source_version:'v1',total:v.section==='captions'?51:0});
  }
  return undefined;
 });
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();fireEvent.click(screen.getByRole('button',{name:'원문 전사 보기 (51)'}));fireEvent.click(screen.getByRole('button',{name:'원문 전사 더 불러오기'}));fireEvent.click(screen.getByRole('button',{name:'회의록 목록으로'}));fireEvent.click(await screen.findByRole('button',{name:/두 번째 회의.*자막/}));await screen.findByRole('heading',{name:'두 번째 회의'});fireEvent.click(screen.getByRole('button',{name:'원문 전사 보기 (51)'}));fireEvent.click(screen.getByRole('button',{name:'원문 전사 더 불러오기'}));await screen.findByText('두 번째 회의의 다음 페이지');
 await act(async()=>abandoned.resolve({items:[{...detail.captions[0],id:'C000098',text:'첫 회의의 오래된 페이지'}],next_cursor:null,source_version:'v1',total:51}));expect(screen.queryByText('첫 회의의 오래된 페이지')).toBeNull();
});

it('saves a row favorite with its revision without opening the meeting or losing focus',async()=>{
 let saved={...detail,favorite:false,metadata_revision:7};const pending=deferred<typeof saved>();
 mockRequests((op,value)=>op==='list'?Promise.resolve([saved]):op==='update_metadata'?pending.promise:undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 const favorite=await screen.findByRole('button',{name:'즐겨찾기 추가'});favorite.focus();fireEvent.click(favorite);fireEvent.click(favorite);
 expect(bridge.invoke.mock.calls.filter(([,args])=>args?.request?.op==='update_metadata')).toHaveLength(1);
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'update_metadata',meeting_id:detail.id,expected_revision:7,patch:{favorite:true}}});
 saved={...saved,favorite:true,metadata_revision:8};await act(async()=>pending.resolve(saved));
 await screen.findByRole('button',{name:'즐겨찾기 해제'});expect(document.activeElement).toBe(favorite);
 expect(screen.queryByRole('heading',{name:'제품 회의'})).toBeNull();
});
it('keeps a rejected row favorite unchanged and exposes the failure',async()=>{
 mockRequests(op=>op==='update_metadata'?Promise.reject(new Error('다른 창에서 수정되었습니다.')):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 fireEvent.click(await screen.findByRole('button',{name:'즐겨찾기 추가'}));
 await screen.findByText('다른 창에서 수정되었습니다.');expect(screen.getByRole('button',{name:'즐겨찾기 추가'}).hasAttribute('disabled')).toBe(false);
});
it('moves a list row to recoverable trash and undoes it without issuing permanent delete',async()=>{
 let trashed=false;
 mockRequests(op=>op==='list'?Promise.resolve(trashed?[]:[detail]):op==='trash'?(trashed=true,Promise.resolve({ok:true})):op==='restore_trash'?(trashed=false,Promise.resolve({ok:true})):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 fireEvent.click(await screen.findByRole('button',{name:'목록에서 휴지통으로 이동'}));
 const undo=await screen.findByRole('button',{name:'되돌리기'});await waitFor(()=>expect(screen.queryByRole('button',{name:/제품 회의.*자막/})).toBeNull());
 await waitFor(()=>expect(undo.hasAttribute('disabled')).toBe(false));fireEvent.click(undo);
 await screen.findByRole('button',{name:/제품 회의.*자막/});expect(bridge.invoke.mock.calls.some(([,args])=>args?.request?.op==='delete')).toBe(false);
});
it('opens transcript directly from the fixed navigation without discarding an edited notes draft',async()=>{
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 fireEvent.click(screen.getByRole('button',{name:'수정'}));fireEvent.change(screen.getByRole('textbox',{name:'회의록 수정'}),{target:{value:'아직 저장하지 않은 메모'}});
 fireEvent.click(screen.getByRole('button',{name:'원문 전사'}));
 await screen.findByText('금요일에 다시 확인합시다.');expect((screen.getByRole('textbox',{name:'회의록 수정'}) as HTMLTextAreaElement).value).toBe('아직 저장하지 않은 메모');
 fireEvent.click(screen.getByRole('button',{name:'회의록 목록으로'}));expect(screen.getByText('저장하지 않은 수정 내용이 있습니다. 변경 내용을 버릴까요?')).toBeTruthy();
});
it('offers a one-click reset button when search returns no matching meetings',async()=>{
 mockRequests((op,req)=>op==='list'?Promise.resolve(req?.query?[]:[detail]):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 await screen.findByRole('button',{name:/제품 회의/});
 const search=screen.getByRole('textbox',{name:'회의록 검색'}) as HTMLInputElement;
 fireEvent.change(search,{target:{value:'없는검색어'}});
 const reset=await screen.findByRole('button',{name:'검색·필터 초기화'});
 fireEvent.click(reset);
 expect(search.value).toBe('');
 await screen.findByRole('button',{name:/제품 회의/});
});
it('filters captions inline inside an opened meeting transcript and clears via reset button',async()=>{
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 fireEvent.click(screen.getByRole('button',{name:'원문 전사'}));
 await screen.findByText('금요일에 다시 확인합시다.');
 const filter=screen.getByRole('textbox',{name:'이 회의 전사 검색'}) as HTMLInputElement;
 fireEvent.change(filter,{target:{value:'없는내용'}});
 expect(screen.getByText('일치하는 전사가 없습니다.')).toBeTruthy();
 fireEvent.click(screen.getByRole('button',{name:'전사 검색 초기화'}));
 expect(filter.value).toBe('');
 expect(screen.getByText('금요일에 다시 확인합시다.')).toBeTruthy();
 fireEvent.change(filter,{target:{value:'금요일'}});
 expect(document.querySelector('.library-transcript mark')?.textContent).toBe('금요일');
 fireEvent.click(screen.getByRole('button',{name:'전사 검색어 지우기'}));
 fireEvent.click(screen.getByRole('button',{name:'00:00 자막 복사'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:expect.stringContaining('금요일에 다시 확인합시다.')}));
 expect(screen.getByRole('button',{name:'00:00 자막 복사됨'}).getAttribute('data-copied')).toBe('true');
});
it('supports Cmd+F to expand and focus transcript search, copies visible transcript, and Cmd+[ to return to list',async()=>{
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);await open();
 fireEvent.keyDown(document,{key:'f',metaKey:true});
 const filter=await screen.findByRole('textbox',{name:'이 회의 전사 검색'});
 await waitFor(()=>expect(document.activeElement).toBe(filter));
 fireEvent.click(screen.getByRole('button',{name:'표시된 전사 복사'}));
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:expect.stringContaining('금요일에 다시 확인합시다.')}));
 expect(screen.getByRole('button',{name:'표시된 전사 복사됨'}).getAttribute('data-copied')).toBe('true');
 fireEvent.keyDown(document,{key:'[',metaKey:true});
 await screen.findByRole('heading',{name:'보관함'});
});
it('displays meeting duration in list rows and triggers print from the notes action bar',async()=>{
 const printSpy=vi.spyOn(window,'print').mockImplementation(()=>{});
 const timed={...detail,started_at:1710000000,ended_at:1710000000+42*60};
 mockRequests(op=>op==='list'?Promise.resolve([timed]):op==='get'?Promise.resolve(timed):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 const row=await screen.findByRole('button',{name:/제품 회의/});
 expect(row.textContent).toContain('42분');
 fireEvent.click(row);
 const printBtn=await screen.findByRole('button',{name:'회의록 인쇄'});
 const badges=document.querySelector('.detail-language-badges');
 expect(badges?.textContent).toContain('한국어');
 expect(badges?.textContent).toContain('English');
 fireEvent.click(printBtn);
 expect(printSpy).toHaveBeenCalledOnce();
 printSpy.mockRestore();
});
it('navigates between archive search input and meeting rows with ArrowDown and ArrowUp',async()=>{
 const second={...detail,id:'meeting-2',title:'두 번째 회의'};
 mockRequests(op=>op==='list'?Promise.resolve([detail,second]):undefined);
 render(<MeetingLibrary active={false} onClose={vi.fn()}/>);
 const firstRow=await screen.findByRole('button',{name:/제품 회의/});
 const secondRow=screen.getByRole('button',{name:/두 번째 회의/});
 const search=screen.getByRole('textbox',{name:'회의록 검색'});
 search.focus();
 fireEvent.keyDown(search,{key:'ArrowDown'});
 expect(document.activeElement).toBe(firstRow);
 fireEvent.keyDown(firstRow,{key:'ArrowDown'});
 expect(document.activeElement).toBe(secondRow);
 fireEvent.keyDown(secondRow,{key:'ArrowUp'});
 expect(document.activeElement).toBe(firstRow);
 fireEvent.keyDown(firstRow,{key:'ArrowUp'});
 expect(document.activeElement).toBe(search);
});
