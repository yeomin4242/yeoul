import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),progress:undefined as undefined|((event:{payload:unknown})=>void)}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
vi.mock('@tauri-apps/api/event',()=>({listen:vi.fn((_name,callback)=>{bridge.progress=callback;return Promise.resolve(()=>{bridge.progress=undefined;});})}));
import {CollectionQuestions,CollectionScope,collectionSelector} from './CollectionQuestions';
import {forgetQuestionDrafts,MeetingAnswer} from './MeetingQuestions';
const members=Array.from({length:55},(_,n)=>({id:'m'+n,title:'회의 '+n,recorded_at:1792000000+n,notices:[]}));
const scope:CollectionScope={selector:{folder:'Project'},fingerprint:'a'.repeat(64),meeting_count:55,source_characters:2_100_015,evidence_count:55,excluded_count:2,first_recorded_at:members[0].recorded_at,last_recorded_at:members[54].recorded_at,members:members.slice(0,50),next_offset:50};
const answer:MeetingAnswer={id:'answer1',question:'변경된 결정은?',language:'ko',created_at:1792000100,found:true,items:[{text:'최종 결정이 변경됐습니다.',sources:[{id:'E_m54_C000055_0',quote:'The task was cancelled.',meeting_id:'m54',meeting_title:'회의 54',kind:'transcript',reference:'C000055'}]}],meetings:members,meeting_ids:members.map(m=>m.id),scanned_chunks:1000,source_characters:scope.source_characters,collection_scope:scope};
const props={filters:{folder:'Project'},search:'',disabled:false,onBusy:vi.fn(),onReference:vi.fn()};
beforeEach(()=>{bridge.invoke.mockReset();props.onBusy.mockReset();props.onReference.mockReset();bridge.invoke.mockImplementation((command,args)=>Promise.resolve(command==='library_request'?args.request.op==='collection_scope'?args.request.offset?{...scope,members:members.slice(50),next_offset:null}:scope:args.request.op==='collection_history'?{items:[],next_cursor:null}:args.request.op==='ask_collection'?answer:[]:undefined));});
afterEach(()=>{cleanup();forgetQuestionDrafts('any');});
async function preview(){fireEvent.click(screen.getByRole('button',{name:'폴더·전체 회의에 질문 열기'}));fireEvent.click(screen.getByRole('button',{name:'질문 범위 확인·새로고침'}));await screen.findByText(/^55개 회의$/);fireEvent.click(screen.getByRole('button',{name:'회의에 질문 열기'}));await waitFor(()=>expect(screen.queryByText('질문 기록을 불러오는 중…')).toBeNull());}
describe('whole archive questions',()=>{
 it('previews all members and sends a server scope hash instead of a capped ID list',async()=>{
  render(<CollectionQuestions {...props} search="budget"/>);await preview();expect(screen.getByText(/텍스트 검색은 질문 범위에 포함되지 않습니다/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('회의 질문'),{target:{value:'변경된 결정은?'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));await screen.findByText('최종 결정이 변경됐습니다.');
  const request=bridge.invoke.mock.calls.find(([command,args])=>command==='library_request'&&args.request.op==='ask_collection')![1].request;
  expect(request).toMatchObject({selector:{folder:'Project'},fingerprint:scope.fingerprint,question:'변경된 결정은?',language:'ko'});expect(request.meeting_ids).toBeUndefined();expect(request.request_id).toBeTruthy();
  fireEvent.click(screen.getByText('답변 당시 인용 1개'));fireEvent.click(screen.getByRole('button',{name:'회의 54 · 원문 [C000055]'}));expect(props.onReference).toHaveBeenCalledWith(answer.items[0].sources[0]);
  fireEvent.click(screen.getByRole('button',{name:'답변 복사'}));await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:expect.stringContaining('검토 범위: 55개 회의')}));
 });
 it('loads scope pages with the same fingerprint and preserves historical coverage pages',async()=>{
  bridge.invoke.mockImplementation((command,args)=>Promise.resolve(command==='library_request'?args.request.op==='collection_scope'?args.request.offset?{...scope,members:members.slice(50),next_offset:null}:scope:args.request.op==='collection_history'?{items:[answer],next_cursor:null}:[]:undefined));
  render(<CollectionQuestions {...props}/>);await preview();fireEvent.click(screen.getByLabelText('대상 회의 확인 (55개)'));fireEvent.click(screen.getByRole('button',{name:'대상 회의 더 보기'}));await waitFor(()=>expect(screen.queryByRole('button',{name:'대상 회의 더 보기'})).toBeNull());
  expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'collection_scope',selector:{folder:'Project'},fingerprint:scope.fingerprint,offset:50}});
  fireEvent.click(screen.getByText(/답변 당시 검토 범위/));fireEvent.click(screen.getByRole('button',{name:'범위 다음 페이지'}));expect(screen.getByText('2 / 3')).toBeTruthy();
 });
 it('requires preview again when filters change, retaining the previous draft and answers',async()=>{
  const view=render(<CollectionQuestions {...props}/>);await preview();fireEvent.change(screen.getByLabelText('회의 질문'),{target:{value:'보존할 초안'}});view.rerender(<CollectionQuestions {...props} filters={{folder:'Other'}}/>);
  expect(screen.getByText(/조건이 변경되었습니다/)).toBeTruthy();expect((screen.getByRole('button',{name:'질문하기'}) as HTMLButtonElement).disabled).toBe(true);expect((screen.getByLabelText('회의 질문') as HTMLTextAreaElement).value).toBe('보존할 초안');
  expect(collectionSelector({favorite:false,tag:'',status:'',sort:'oldest',trash:true})).toEqual({});
 });
 it('ignores another request progress and cancels the actual native operation without clearing the draft',async()=>{
  let reject!:(e:Error)=>void;const pending=new Promise((_resolve,rejection)=>{reject=rejection;});
  bridge.invoke.mockImplementation((command,args)=>command==='cancel_notes'?(reject(new Error('취소됨')),Promise.resolve()):command==='library_request'&&args.request.op==='ask_collection'?pending:Promise.resolve(command==='library_request'?args.request.op==='collection_scope'?scope:{items:[],next_cursor:null}:undefined));
  render(<CollectionQuestions {...props}/>);await preview();fireEvent.change(screen.getByLabelText('회의 질문'),{target:{value:'취소 후 유지'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));
  const request=bridge.invoke.mock.calls.find(([,args])=>args?.request?.op==='ask_collection')![1].request;
  act(()=>bridge.progress?.({payload:{request_id:'other',stage:'scanning',processed_meetings:999,total_meetings:999,scanned_chunks:999}}));expect(screen.queryByText(/999\/999/)).toBeNull();
  act(()=>bridge.progress?.({payload:{request_id:request.request_id,stage:'scanning',processed_meetings:21,total_meetings:55,scanned_chunks:40}}));expect(screen.getByText('전체 기록 검토 · 21/55개 회의 · 40개 구간')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:'답변 취소'}));await screen.findByRole('alert');expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes');expect((screen.getByLabelText('회의 질문') as HTMLTextAreaElement).value).toBe('취소 후 유지');expect(props.onBusy).toHaveBeenLastCalledWith(false);
 });
 it('finds historical scopes and reads old answers even when the folder is now empty',async()=>{
  const empty={...scope,meeting_count:0,source_characters:0,evidence_count:0,members:[],next_offset:null,first_recorded_at:null,last_recorded_at:null};
  bridge.invoke.mockImplementation((command,args)=>Promise.resolve(command==='library_request'?args.request.op==='collection_scopes'?{items:[{selector:{folder:'Project'},last_question_at:answer.created_at,question_count:1}],next_cursor:null}:args.request.op==='collection_scope'?empty:args.request.op==='collection_history'?{items:[answer],next_cursor:null}:[]:undefined));
  render(<CollectionQuestions {...props} filters={{folder:'Renamed'}}/>);fireEvent.click(screen.getByRole('button',{name:'폴더·전체 회의에 질문 열기'}));await screen.findByText('이전 전체 질문 범위 (1개)');fireEvent.click(screen.getByText('이전 전체 질문 범위 (1개)'));fireEvent.change(screen.getByLabelText('이전 전체 질문 범위'),{target:{value:JSON.stringify({folder:'Project'})}});
  fireEvent.click(screen.getByRole('button',{name:'질문 범위 확인·새로고침'}));await screen.findByText(/^0개 회의$/);fireEvent.click(screen.getByRole('button',{name:'회의에 질문 열기'}));await screen.findByText('최종 결정이 변경됐습니다.');expect((screen.getByRole('button',{name:'질문하기'}) as HTMLButtonElement).disabled).toBe(true);
  expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'collection_history',selector:{folder:'Project'}}});
 });
 it('keeps prior answers on a changed source error and uses all archive scope explicitly',async()=>{
  bridge.invoke.mockImplementation((command,args)=>command==='library_request'&&args.request.op==='ask_collection'?Promise.reject(new Error('질문 범위나 원문이 변경되었습니다.')):Promise.resolve(command==='library_request'?args.request.op==='collection_scope'?{...scope,selector:{}}:args.request.op==='collection_history'?{items:[answer],next_cursor:null}:[]:undefined));
  render(<CollectionQuestions {...props}/>);fireEvent.click(screen.getByRole('button',{name:'폴더·전체 회의에 질문 열기'}));fireEvent.change(screen.getByLabelText('전체 질문 범위'),{target:{value:'all'}});fireEvent.click(screen.getByRole('button',{name:'질문 범위 확인·새로고침'}));await screen.findByText(/^55개 회의$/);fireEvent.click(screen.getByRole('button',{name:'회의에 질문 열기'}));await screen.findByText('최종 결정이 변경됐습니다.');
  fireEvent.change(screen.getByLabelText('회의 질문'),{target:{value:'다시 확인'}});fireEvent.click(screen.getByRole('button',{name:'질문하기'}));await screen.findByRole('alert');expect(screen.getByText('최종 결정이 변경됐습니다.')).toBeTruthy();expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'collection_scope',selector:{}}});
 });
});
