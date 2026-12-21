import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {MeetingPreparations,Preparation,PreparationAgenda} from './MeetingPreparations';
const plan:Preparation={id:'p',title:'다음 검토',agenda:'결정 확인',language:'ko',scheduled_at:null,related_meeting_ids:['old'],related_meetings:[{id:'old',title:'이전 회의',unavailable:false,started_at:10}],revision:2,created_at:10,updated_at:20,archived:false,started_meeting_id:null,notice:'',brief_stale:false,sources_unavailable:false,brief:{found:true,generated_at:20,input_snapshot:{title:'다음 검토',agenda:'결정 확인',language:'ko',scheduled_at:null,related_meeting_ids:['old']},items:[{text:'금요일에 확인하기로 했습니다.',sources:[{id:'E000001',meeting_id:'old',meeting_title:'이전 회의',kind:'transcript',reference:'C000001',quote:'The deadline is Friday.',language:'en'}]}]}};
const empty=()=>({onBusy:vi.fn(),onUnsafeDraft:vi.fn(),onReference:vi.fn(),onApply:vi.fn()});
function deferred(){let resolve!:(value:any)=>void;let reject!:(reason:any)=>void;return {promise:new Promise((a,b)=>{resolve=a;reject=b;}),resolve,reject};}
async function load(){await screen.findByRole('button',{name:/다음 검토.*예정 일시 없음/});fireEvent.click(screen.getByRole('button',{name:/다음 검토.*예정 일시 없음/}));await screen.findByRole('textbox',{name:'이번 회의 아젠다'});}
beforeEach(()=>{localStorage.clear();bridge.invoke.mockReset();bridge.invoke.mockImplementation(async(command,{request}={})=>{if(command!=='library_request')return;if(request.op==='preparations')return {items:[{...plan,has_brief:true}],next_cursor:null};if(request.op==='list')return [{id:'old',title:'이전 회의',status:'completed',started_at:10}];if(request.op==='get_preparation')return plan;return undefined;});});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
describe('pre-meeting preparations',()=>{
 it('creates with a stable client id, preserves the agenda, and only generates after saving',async()=>{
  const original=bridge.invoke.getMockImplementation()!;bridge.invoke.mockImplementation(async(command,args)=>{const r=args?.request;if(r?.op==='save_preparation')return {...plan,...r.preparation,id:r.preparation_id,revision:1,brief:null};return original(command,args);});const props=empty();render(<MeetingPreparations disabled={false} {...props}/>);fireEvent.click(screen.getByRole('button',{name:'새 회의 준비'}));
  fireEvent.change(screen.getByRole('textbox',{name:'준비 회의 제목'}),{target:{value:'실제 회의 준비'}});fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'배포 승인 여부를 확인한다.'}});await screen.findByRole('checkbox',{name:/이전 회의/});fireEvent.click(screen.getByRole('checkbox',{name:/이전 회의/}));
  const recovered=JSON.parse(localStorage.getItem('yeoul-preparation-editor')!);fireEvent.click(screen.getByRole('button',{name:'회의 준비 저장'}));await screen.findByText('회의 준비를 저장했습니다.');const request=bridge.invoke.mock.calls.find(([,a])=>a?.request?.op==='save_preparation')![1].request;
  expect(request.preparation_id).toBe(recovered.id);expect(request.expected_revision).toBe(0);expect(request.preparation.related_meeting_ids).toEqual(['old']);expect(request.preparation.agenda).toBe('배포 승인 여부를 확인한다.');await waitFor(()=>expect(localStorage.getItem('yeoul-preparation-editor')).toBeNull());expect(bridge.invoke.mock.calls.some(([,a])=>a?.request?.op==='generate_preparation')).toBe(false);
 });
 it('opens exact source evidence and applies the saved revision without mixing agenda into facts',async()=>{
  const props=empty();render(<MeetingPreparations disabled={false} {...props}/>);await load();expect(screen.getByText('금요일에 확인하기로 했습니다.')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'이전 회의 · C000001'}));expect(props.onReference).toHaveBeenCalledWith(plan.brief!.items[0].sources[0]);fireEvent.click(screen.getByRole('button',{name:'회의 시작에 사용'}));expect(props.onApply).toHaveBeenCalledWith(plan);
  fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'저장 전 변경'}});expect((screen.getByRole('button',{name:'회의 시작에 사용'}) as HTMLButtonElement).disabled).toBe(true);expect((screen.getByRole('button',{name:'이전 기록으로 브리핑'}) as HTMLButtonElement).disabled).toBe(true);
 });
 it('keeps a conflicting draft through unmount and retains its old expected revision',async()=>{
  const original=bridge.invoke.getMockImplementation()!;bridge.invoke.mockImplementation((command,args)=>args?.request?.op==='save_preparation'?Promise.reject('먼저 변경됨'):original(command,args));let view=render(<MeetingPreparations disabled={false} {...empty()}/>);await load();fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'내 초안'}});fireEvent.click(screen.getByRole('button',{name:'회의 준비 저장'}));await screen.findByRole('alert');view.unmount();
  bridge.invoke.mockImplementation((command,args)=>args?.request?.op==='get_preparation'?Promise.resolve({...plan,revision:3,agenda:'서버 변경'}):args?.request?.op==='save_preparation'?Promise.reject('먼저 변경됨'):original(command,args));view=render(<MeetingPreparations disabled={false} {...empty()}/>);await screen.findByRole('textbox',{name:'이번 회의 아젠다'});expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).value).toBe('내 초안');fireEvent.click(screen.getByRole('button',{name:'회의 준비 저장'}));await screen.findByRole('alert');expect(bridge.invoke.mock.calls.filter(([,a])=>a?.request?.op==='save_preparation').slice(-1)[0][1].request.expected_revision).toBe(2);
 });
 it('cancels generation then waits for rollback and reloads the original brief revision',async()=>{
  const pending=deferred(),props=empty(),original=bridge.invoke.getMockImplementation()!;let probes=0;bridge.invoke.mockImplementation((command,args)=>{if(args?.request?.op==='generate_preparation')return pending.promise;if(args?.request?.op==='get_preparation'&&probes++>0)return Promise.resolve({...plan,revision:4,generation_in_progress:false});return original(command,args);});render(<MeetingPreparations disabled={false} {...props}/>);await load();fireEvent.click(screen.getByRole('button',{name:'이전 기록으로 브리핑'}));expect(props.onBusy).toHaveBeenCalledWith(true);fireEvent.click(screen.getByRole('button',{name:'준비 브리핑 취소'}));expect(bridge.invoke).toHaveBeenCalledWith('cancel_notes');await act(async()=>pending.reject('취소했습니다.'));await waitFor(()=>expect(props.onBusy).toHaveBeenLastCalledWith(false));expect(screen.getByText('금요일에 확인하기로 했습니다.')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'회의 시작에 사용'}));expect(props.onApply).toHaveBeenCalledWith(expect.objectContaining({revision:4}));
 });
 it('prevents navigation loss, can copy before discarding, and clones used plans without model facts',async()=>{
  render(<MeetingPreparations disabled={false} {...empty()}/>);await load();fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'보존할 초안'}});fireEvent.click(screen.getByRole('button',{name:'새 회의 준비'}));expect(screen.getByRole('alert').textContent).toContain('저장하지 않은 변경');fireEvent.click(screen.getByRole('button',{name:'초안 복사'}));await screen.findByText('작성 중인 준비 초안을 복사했습니다.');expect(bridge.invoke).toHaveBeenCalledWith('copy_notes',{text:expect.stringContaining('보존할 초안')});fireEvent.click(screen.getByRole('button',{name:'계속 수정'}));expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).value).toBe('보존할 초안');
 });
 it('hides unavailable stale facts, protects read-only plans, and keeps upcoming agenda literal',async()=>{
  const original=bridge.invoke.getMockImplementation()!;bridge.invoke.mockImplementation((command,args)=>args?.request?.op==='get_preparation'?Promise.resolve({...plan,brief:null,brief_stale:true,started_meeting_id:'finished'}):original(command,args));render(<MeetingPreparations disabled={false} {...empty()}/>);await load();expect(screen.queryByText('The deadline is Friday.')).toBeNull();expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).matches(':disabled')).toBe(true);fireEvent.click(screen.getByRole('button',{name:'준비 사본 만들기'}));expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).matches(':disabled')).toBe(false);expect(screen.getByRole('textbox',{name:'준비 회의 제목'}).getAttribute('value')).toBe('다음 검토 사본');
 });
 it('requires explicit protection on storage failure and never renders upcoming agenda as HTML',async()=>{
  vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw new Error('quota');});const props=empty();const view=render(<MeetingPreparations disabled={false} {...props}/>);fireEvent.click(screen.getByRole('button',{name:'새 회의 준비'}));fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'keep'}});await waitFor(()=>expect(props.onUnsafeDraft).toHaveBeenCalledWith(true));expect(screen.getByRole('alert').textContent).toContain('초안을 이 Mac에 기억하지 못했습니다');view.unmount();
  const {container}=render(<PreparationAgenda value={{id:'p',revision:1,title:'<script>x</script>',agenda:'<img src=x onerror=alert(1)>',language:'ko',scheduled_at:null,prepared_at:0}}/>);expect(container.querySelector('img')).toBeNull();expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeTruthy();
 });
});

it('rechecks changed source evidence on return without rebasing an unsaved agenda',async()=>{
 const props=empty(),original=bridge.invoke.getMockImplementation()!;let changed=false;
 bridge.invoke.mockImplementation((command,args)=>args?.request?.op==='get_preparation'&&changed?Promise.resolve({...plan,revision:3,brief:null,brief_stale:true,related_meetings:[{...plan.related_meetings[0],status:'interrupted',notices:['음성 구간 누락']}] }):original(command,args));
 const view=render(<MeetingPreparations disabled={false} visible {...props}/>);await load();
 fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'내 미저장 아젠다'}});
 view.rerender(<MeetingPreparations disabled={false} visible={false} {...props}/>);changed=true;
 expect(screen.queryByText('The deadline is Friday.')).toBeNull();view.rerender(<MeetingPreparations disabled={false} visible {...props}/>);
 await screen.findByText('참고 기록이 달라져 이전 브리핑을 숨겼습니다. 최신 기록으로 다시 생성해 주세요.');
 expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).value).toBe('내 미저장 아젠다');
 expect(JSON.parse(localStorage.getItem('yeoul-preparation-editor')!).revision).toBe(2);
 expect(screen.getByText('이전 회의 · 음성 구간 누락')).toBeTruthy();expect(screen.queryByText('The deadline is Friday.')).toBeNull();
});
it('hides unverified quotes after a return request fails and restores them only after a successful refresh',async()=>{
 const props=empty(),original=bridge.invoke.getMockImplementation()!;let failed=false;
 bridge.invoke.mockImplementation((command,args)=>args?.request?.op==='get_preparation'&&failed?Promise.reject('연결 확인 실패'):original(command,args));
 const view=render(<MeetingPreparations disabled={false} visible {...props}/>);await load();view.rerender(<MeetingPreparations disabled={false} visible={false} {...props}/>);failed=true;view.rerender(<MeetingPreparations disabled={false} visible {...props}/>);
 await screen.findByRole('alert');expect(screen.queryByText('The deadline is Friday.')).toBeNull();failed=false;
 fireEvent.click(screen.getByRole('button',{name:'최신 준비 불러오기'}));await screen.findByText('The deadline is Friday.');
});
it('discards a stale pagination response after searching another preparation scope',async()=>{
 const props=empty(),original=bridge.invoke.getMockImplementation()!,older=deferred();
 bridge.invoke.mockImplementation((command,args)=>{const r=args?.request;if(r?.op==='preparations')return r.cursor?older.promise:Promise.resolve({items:[{...plan,title:r.query?'새 검색 결과':'첫 페이지'}],next_cursor:r.query?null:'p'});return original(command,args);});
 render(<MeetingPreparations disabled={false} {...props}/>);await screen.findByRole('button',{name:/첫 페이지.*예정 일시 없음/});fireEvent.click(screen.getByRole('button',{name:'회의 준비 더 보기'}));
 fireEvent.change(screen.getByRole('searchbox',{name:'회의 준비 검색'}),{target:{value:'새 검색'}});await screen.findByRole('button',{name:/새 검색 결과.*예정 일시 없음/});
 await act(async()=>older.resolve({items:[{...plan,id:'stale',title:'오래된 다음 페이지'}],next_cursor:null}));expect(screen.queryByRole('button',{name:/오래된 다음 페이지/})).toBeNull();
});

it('calendar navigation preserves an unsaved preparation and only loads after an explicit discard',async()=>{
 const props=empty();const view=render(<MeetingPreparations disabled={false} {...props}/>);await load();fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'보존할 일정 준비'}});
 view.rerender(<MeetingPreparations disabled={false} {...props} openRequest={{id:'calendar-target',sequence:1,notice:'캘린더 시각이 변경되었습니다.'}}/>);
 expect(screen.getByRole('alert').textContent).toContain('저장하지 않은 변경');expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).value).toBe('보존할 일정 준비');
 expect(bridge.invoke.mock.calls.some(([,args])=>args?.request?.preparation_id==='calendar-target')).toBe(false);
 fireEvent.click(screen.getByRole('button',{name:'변경을 버리고 이동'}));await screen.findByText('캘린더 시각이 변경되었습니다.');
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'get_preparation',preparation_id:'calendar-target'}});
});
it('refetches a pending preparation after source invalidation and rejects its late old brief',async()=>{
 const first=deferred(),original=bridge.invoke.getMockImplementation()!;let gets=0;
 bridge.invoke.mockImplementation((command,args)=>args?.request?.op==='get_preparation'?(++gets===1?first.promise:Promise.resolve({...plan,revision:3,brief:null,notice:'참고 전사가 삭제되었습니다.'})):original(command,args));
 const props=empty(),view=render(<MeetingPreparations disabled={false} {...props}/>);
 fireEvent.click(await screen.findByRole('button',{name:/다음 검토.*예정 일시 없음/}));await waitFor(()=>expect(gets).toBe(1));view.rerender(<MeetingPreparations disabled={false} {...props} sourceEpoch={1}/>);
 await screen.findByRole('textbox',{name:'이번 회의 아젠다'});await act(async()=>first.resolve(plan));
 expect(screen.queryByText('금요일에 확인하기로 했습니다.')).toBeNull();expect((screen.getByRole('textbox',{name:'이번 회의 아젠다'}) as HTMLTextAreaElement).value).toBe('결정 확인');
});
it('shows visible unsaved draft text and marks copied preparation visually',async()=>{
 const props=empty();render(<MeetingPreparations disabled={false} {...props}/>);await load();
 fireEvent.click(screen.getByRole('button',{name:'회의 준비 복사'}));
 await waitFor(()=>expect(screen.getByRole('button',{name:'회의 준비 복사'}).getAttribute('data-copied')).toBe('true'));
 fireEvent.change(screen.getByRole('textbox',{name:'이번 회의 아젠다'}),{target:{value:'변경된 초안'}});
 expect(screen.getByText('저장하지 않은 초안')).toBeTruthy();
});
