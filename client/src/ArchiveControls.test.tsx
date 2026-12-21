import React from "react";
import {cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock("@tauri-apps/api/core",()=>({invoke:bridge.invoke}));
import {ArchiveFilters,MeetingMetadata,NotesHistory,emptyCatalog} from "./ArchiveControls";
afterEach(()=>{cleanup();bridge.invoke.mockReset();});
it("edits meeting metadata with CAS and keeps the draft on rejection",async()=>{
 const saved=vi.fn(),dirty=vi.fn();bridge.invoke.mockRejectedValue(new Error("정보가 먼저 변경되었습니다."));
 render(<MeetingMetadata meeting={{id:"m",title:"original",metadata_revision:2}} disabled={false} onSaved={saved} onDirty={dirty}/>);
 fireEvent.click(screen.getByText("제목·폴더·즐겨찾기"));fireEvent.change(screen.getByLabelText("회의 제목"),{target:{value:"new title"}});fireEvent.change(screen.getByLabelText("회의 폴더"),{target:{value:"Product"}});
 fireEvent.click(screen.getByRole("button",{name:"회의 정보 저장"}));await screen.findByRole("alert");
 expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"update_metadata",meeting_id:"m",expected_revision:2,patch:{title:"new title",folder:"Product"}}});
 expect((screen.getByLabelText("회의 제목") as HTMLInputElement).value).toBe("new title");expect(saved).not.toHaveBeenCalled();expect(dirty).toHaveBeenCalledWith(true);
});
it("sends collection filters including a folder whose name matches a UI sentinel",()=>{
 const change=vi.fn();render(<ArchiveFilters value={{}} onChange={change} catalog={{folders:["@all"],tags:["ASR"],trash_count:2}}/>);
 fireEvent.click(screen.getByLabelText("폴더·태그·날짜 필터"));fireEvent.change(screen.getByLabelText("회의 폴더 필터"),{target:{value:JSON.stringify("@all")}});expect(change).toHaveBeenCalledWith({folder:"@all"});
 fireEvent.click(screen.getByRole("button",{name:"휴지통 (2)"}));expect(change).toHaveBeenCalledWith({trash:true});
});
it("previews the exact version and restores against the current note revision",async()=>{
 bridge.invoke.mockImplementation((_name,args)=>Promise.resolve(args.request.op==="notes_history"?[{id:4,revision:1,reason:"수정 저장",created_at:1}]:args.request.op==="notes_version"?{id:4,revision:1,notes:"old notes [N000001]",note_sources:{N000001:"original memo"}}:{id:"m",notes_revision:4,notes:"old notes"}));
 const restored=vi.fn();render(<NotesHistory meeting={{id:"m",title:"title",notes_revision:3}} disabled={false} onRestored={restored}/>);
 fireEvent.click(screen.getByRole("button",{name:"정리본 이력 보기"}));fireEvent.click(await screen.findByRole("button",{name:/버전 1 · 수정 저장/}));await screen.findByRole("heading",{name:"버전 1 미리보기"});
 fireEvent.click(screen.getByRole("button",{name:"이 버전으로 복원"}));await waitFor(()=>expect(restored).toHaveBeenCalled());
 expect(bridge.invoke).toHaveBeenCalledWith("library_request",{request:{op:"restore_version",meeting_id:"m",version_id:4,expected_revision:3}});
});

it("keeps a selected empty folder visible after the catalog loses its last meeting",()=>{
 render(<ArchiveFilters value={{folder:"Product",tag:"ASR"}} onChange={vi.fn()} catalog={{folders:[],tags:[],trash_count:1}}/>);
 fireEvent.click(screen.getByLabelText("폴더·태그·날짜 필터"));
 expect((screen.getByLabelText("회의 폴더 필터") as HTMLSelectElement).value).toBe(JSON.stringify("Product"));
 expect((screen.getByLabelText("회의 태그 필터") as HTMLSelectElement).value).toBe("ASR");
});

it('derives date fields from the applied filters and allows removing one condition',()=>{
 const changed=vi.fn();const value={favorite:true,date_from:new Date('2026-11-01T00:00:00').getTime()/1000,folder:'제품'};
 const view=render(<ArchiveFilters value={value} onChange={changed} catalog={emptyCatalog}/>);
 expect((screen.getByLabelText('회의 검색 시작일') as HTMLInputElement).value).toBe('2026-11-01');
 fireEvent.click(screen.getByRole('button',{name:'시작일 필터 해제'}));expect(changed).toHaveBeenLastCalledWith({favorite:true,folder:'제품'});
 view.rerender(<ArchiveFilters value={{favorite:true}} onChange={changed} catalog={emptyCatalog}/>);
 expect((screen.getByLabelText('회의 검색 시작일') as HTMLInputElement).value).toBe('');
});
