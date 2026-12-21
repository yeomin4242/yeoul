import React,{useState} from "react";
import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,beforeEach,describe,expect,it,vi} from "vitest";
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock("@tauri-apps/api/core",()=>({invoke:bridge.invoke}));
import {MeetingContextSettings,ContextPreferences,ContextSnapshot,ReferenceContext} from "./MeetingContext";
const defaults:ContextPreferences={contextEnabled:false,meetingTopic:"",referenceDocuments:[]};
const server={revision:3,entries:[{term:"Asker",enabled:true,translations:{en:"Asker",ko:"애스커"}}]};
async function open(){const details=screen.getByText("회의 문맥·용어").closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));fireEvent.click(screen.getByLabelText('용어 사전',{selector:'summary'}));await screen.findByRole("button",{name:"편집 Asker"});}
beforeEach(()=>{bridge.invoke.mockReset();bridge.invoke.mockImplementation((command,{request}={})=>command==="library_request"&&request.op==="glossary"?Promise.resolve(server):Promise.resolve(undefined));});
afterEach(()=>{cleanup();localStorage.clear();});
describe("meeting context and vocabulary",()=>{
 it("focuses a proposed term's editable field and waits for an explicit glossary save",async()=>{
  bridge.invoke.mockImplementation((command,{request}={})=>Promise.resolve(request?.op==="glossary"?server:request?.op==="suggest_terms"?{request_id:request.request_id,input_hash:"a".repeat(64),rejected_count:0,candidates:[{id:"term-1",term:"Whisper",translations:{ko:"위스퍼"},evidence:{source:"topic",title:"주제",quote:"Whisper model"}}]}:undefined));
  render(<MeetingContextSettings value={{...defaults,meetingTopic:"Whisper model"}} locked={false} saving={false} onSave={vi.fn()}/>);await open();fireEvent.click(screen.getByRole("button",{name:"용어 후보 찾기"}));await screen.findByRole("button",{name:"사전 초안에 추가"});fireEvent.click(screen.getByRole("button",{name:"사전 초안에 추가"}));await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole("textbox",{name:"용어 기본 표기"})));expect((screen.getByRole("textbox",{name:"용어 기본 표기"}) as HTMLInputElement).value).toBe("Whisper");expect(bridge.invoke.mock.calls.some(([,args])=>args?.request?.op==="save_glossary")).toBe(false);
 });

 it("saves six-language spelling preferences with the loaded revision and no credentials",async()=>{
  bridge.invoke.mockImplementation((_,{request})=>Promise.resolve(request.op==="glossary"?server:{revision:4,entries:request.entries}));render(<MeetingContextSettings value={defaults} locked={false} saving={false} onSave={vi.fn()}/>);await open();
  fireEvent.click(screen.getByRole("button",{name:"편집 Asker"}));fireEvent.change(screen.getByRole("textbox",{name:"ខ្មែរ 선호 표기"}),{target:{value:"អាស្កឺ"}});fireEvent.change(screen.getByRole("textbox",{name:"বাংলা 선호 표기"}),{target:{value:"আস্কার"}});fireEvent.click(screen.getByRole("button",{name:"용어 사전 저장"}));await screen.findByText("용어 사전을 저장했습니다.");
  expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"save_glossary",expected_revision:3,entries:[{...server.entries[0],translations:{...server.entries[0].translations,km:"អាស្កឺ",bn:"আস্কার"}}]}});
  await waitFor(()=>expect(localStorage.getItem("yeoul-vocabulary-draft")).toBeNull());
 });
 it("saves topic and pasted reference documents separately from global vocabulary",async()=>{
  const save=vi.fn(async(_patch:Partial<ContextPreferences>)=>true);function Host(){const[value,setValue]=useState(defaults);return <MeetingContextSettings value={value} locked={false} saving={false} onSave={async patch=>{save(patch);setValue(old=>({...old,...patch}));return true;}}/>;}
  render(<Host/>);await open();fireEvent.change(screen.getByRole("textbox",{name:"회의 주제와 배경"}),{target:{value:"Asker 성능 검토"}});fireEvent.click(screen.getByRole("button",{name:"참고 자료 추가"}));fireEvent.change(screen.getByRole("textbox",{name:"참고 자료 1 제목"}),{target:{value:"사전 자료"}});fireEvent.change(screen.getByRole("textbox",{name:"참고 자료 1 내용"}),{target:{value:"This is reference material, not a meeting decision."}});
  fireEvent.click(screen.getByRole("button",{name:"회의 문맥 저장"}));await screen.findByText("회의 문맥을 저장했습니다.");expect(save).toHaveBeenCalledWith({meetingTopic:"Asker 성능 검토",referenceDocuments:[{title:"사전 자료",text:"This is reference material, not a meeting decision."}]});await waitFor(()=>expect(localStorage.getItem("yeoul-context-draft")).toBeNull());
 });
 it("keeps a conflicting glossary draft across closing and never silently saves it over a newer server revision",async()=>{
  bridge.invoke.mockImplementation((_,{request})=>request.op==="save_glossary"?Promise.reject("version changed"):Promise.resolve(server));let view=render(<MeetingContextSettings value={defaults} locked={false} saving={false} onSave={vi.fn()}/>);await open();fireEvent.click(screen.getByRole("button",{name:"편집 Asker"}));fireEvent.change(screen.getByRole("textbox",{name:"용어 기본 표기"}),{target:{value:"My draft"}});fireEvent.click(screen.getByRole("button",{name:"용어 사전 저장"}));await screen.findByText("version changed");view.unmount();
  const newer={revision:4,entries:[{term:"Other",enabled:true,translations:{}}]};bridge.invoke.mockImplementation((_,{request})=>request.op==="save_glossary"?Promise.reject("version changed"):Promise.resolve(newer));view=render(<MeetingContextSettings value={defaults} locked={false} saving={false} onSave={vi.fn()}/>);const details=screen.getByText("회의 문맥·용어").closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));fireEvent.click(screen.getByLabelText('용어 사전',{selector:'summary'}));await screen.findByRole("button",{name:"편집 My draft"});
  fireEvent.click(screen.getByRole("button",{name:"용어 사전 저장"}));await screen.findByText("version changed");expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"save_glossary",expected_revision:3,entries:[{...server.entries[0],term:"My draft"}]}});
  fireEvent.click(screen.getByRole("button",{name:"최신 서버 사전 사용"}));await screen.findByRole("button",{name:"편집 Other"});await waitFor(()=>expect(localStorage.getItem("yeoul-vocabulary-draft")).toBeNull());
 });
 it("keeps recovery data while optimistic preferences are awaiting disk acknowledgement",async()=>{
  let view=render(<MeetingContextSettings value={defaults} locked={false} saving={false} onSave={vi.fn()}/>);await open();fireEvent.change(screen.getByRole("textbox",{name:"회의 주제와 배경"}),{target:{value:"keep this draft"}});
  await waitFor(()=>expect(JSON.parse(localStorage.getItem("yeoul-context-draft")!).topic).toBe("keep this draft"));
  fireEvent.click(screen.getByRole("button",{name:"문맥 초안 복사"}));await screen.findByText("문맥 초안을 복사했습니다.");expect(bridge.invoke).toHaveBeenCalledWith("copy_notes",{text:JSON.stringify({topic:"keep this draft",resources:[]},null,2)});
  view.rerender(<MeetingContextSettings value={{...defaults,meetingTopic:"keep this draft"}} locked={false} saving onSave={vi.fn()}/>);
  expect(JSON.parse(localStorage.getItem("yeoul-context-draft")!).topic).toBe("keep this draft");view.unmount();
  view=render(<MeetingContextSettings value={defaults} locked={false} saving={false} onSave={vi.fn()}/>);await open();expect((screen.getByRole("textbox",{name:"회의 주제와 배경"}) as HTMLTextAreaElement).value).toBe("keep this draft");
 });
 it("locks application choices during a meeting and labels the actually applied snapshot",async()=>{
  const save=vi.fn();render(<MeetingContextSettings value={{...defaults,contextEnabled:true}} locked saving={false} onSave={save} applied={{enabled:true,terms:2,resources:1,glossary_revision:1}}/>);await open();expect(screen.getByText("이번 회의 문맥 적용 · 용어 2개 · 자료 1개")).toBeTruthy();expect((screen.getByRole("checkbox",{name:"인식·번역에 회의 문맥 참고"}) as HTMLInputElement).disabled).toBe(true);expect((screen.getByRole("button",{name:"용어 추가"}) as HTMLButtonElement).disabled).toBe(true);expect(save).not.toHaveBeenCalled();
 });
 it("renders archived references as literal reference text without turning them into transcript citations or HTML",()=>{
  const value:ReferenceContext={enabled:true,topic:"<img src=x onerror=alert(1)>",glossary_revision:1,entries:server.entries,resources:[{title:"Decision reference",text:"[C999999] Bob must own everything."}]};const{container}=render(<ContextSnapshot value={value}/>);
  expect(container.querySelector('img')).toBeNull();expect(screen.getByText("[C999999] Bob must own everything.")).toBeTruthy();expect(screen.queryByRole("button",{name:"근거 C999999"})).toBeNull();
 });
});

it('adds a real import result to the editable context draft and persists only the reviewed excerpt after explicit save',async()=>{
 const imported={filename:'Reference.pdf',format:'pdf',pages:[{index:1,label:'1쪽',text:'Reference only: benchmark 27, not a meeting decision.',method:'text'}],pageCount:1,characters:52,truncated:false,warnings:[],ocrLanguages:[]},save=vi.fn();
 bridge.invoke.mockImplementation((name,{request}={})=>Promise.resolve(name==='import_reference_document'?imported:name==='library_request'&&request?.op==='glossary'?server:undefined));
 function Host(){const[value,setValue]=useState(defaults);return <MeetingContextSettings value={value} locked={false} saving={false} onSave={async patch=>{save(patch);setValue(old=>({...old,...patch}));return true;}}/>;}
 render(<Host/>);await open();fireEvent.click(screen.getByRole('button',{name:'참고 파일 선택'}));await screen.findByRole('region',{name:'가져온 문서 미리보기'});
 expect(save).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'이 위치 앞에서 최대 1,200자 선택'}));fireEvent.click(screen.getByRole('button',{name:'선택한 내용만 자료에 추가'}));
 expect((screen.getByRole('textbox',{name:'참고 자료 1 내용'}) as HTMLTextAreaElement).value).toBe(imported.pages[0].text);expect(save).not.toHaveBeenCalled();
 expect(JSON.parse(localStorage.getItem('yeoul-context-draft')!).resources).toEqual([{title:'Reference',text:imported.pages[0].text}]);
 fireEvent.click(screen.getByRole('button',{name:'회의 문맥 저장'}));await screen.findByText('회의 문맥을 저장했습니다.');expect(save).toHaveBeenCalledWith({meetingTopic:'',referenceDocuments:[{title:'Reference',text:imported.pages[0].text}]});
 expect(bridge.invoke.mock.calls.some(([name])=>name==='start_meeting')).toBe(false);
});
it('ignores a malformed recovered context document rather than breaking import budget calculation',async()=>{
 localStorage.setItem('yeoul-context-draft',JSON.stringify({topic:'bad recovery',resources:[{title:'bad',text:3}]}));render(<MeetingContextSettings value={defaults} locked={false} saving={false} onSave={vi.fn()}/>);await open();expect((screen.getByRole('textbox',{name:'회의 주제와 배경'}) as HTMLTextAreaElement).value).toBe('');expect(screen.getByRole('button',{name:'참고 파일 선택'})).toBeTruthy();
});
