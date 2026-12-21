import React from 'react';
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {NotesDocument} from './NotesDocument';
afterEach(cleanup);
const notes='## 다음 할 일\n- **PR 올리기** · 담당자: 민수 · 기한: 내일 [C000001]\n- **설계 검토** · 담당자: Dana [S000001]\n- **후속 시험** [N000001]';
it('groups explicit owners and keeps unassigned tasks with original evidence and deadlines',()=>{
 const open=vi.fn();render(<NotesDocument text={notes} onReference={open}/>);
 expect(screen.getByRole('heading',{name:'민수',level:4})).toBeTruthy();expect(screen.getByRole('heading',{name:'담당 미정'})).toBeTruthy();expect(screen.getByText(/기한: 내일/)).toBeTruthy();
 for(const id of ['C000001','S000001','N000001'])fireEvent.click(screen.getByRole('button',{name:`근거 ${id}`}));
 expect(open.mock.calls.map(call=>call[0])).toEqual(['C000001','S000001','N000001']);expect(screen.getByRole('status').textContent).toBe('3개의 할 일');
});
it('filters owners without changing saved notes and restores all after an owner is removed',()=>{
 const view=render(<NotesDocument text={notes}/>);fireEvent.change(screen.getByRole('combobox',{name:'할 일 담당자'}),{target:{value:'owner:Dana'}});
 expect(screen.queryByText('PR 올리기')).toBeNull();expect(screen.getByText('설계 검토')).toBeTruthy();expect(screen.getByRole('status').textContent).toBe('1개의 할 일');
 view.rerender(<NotesDocument text={notes.replace('담당자: Dana','담당자: 민수')}/>);expect(screen.getByText('PR 올리기')).toBeTruthy();expect(screen.getByText('설계 검토')).toBeTruthy();
});
it('leaves non-action sections and notes without owner fields in their original hierarchy',()=>{
 const view=render(<NotesDocument text={'## 주요 논의\n- 정책에 Owner: Alex라고 쓰기 [C000001]\n\n## 다음 할 일\n- **검토** [C000002]'}/>);
 expect(screen.queryByRole('combobox')).toBeNull();expect(view.container.querySelector('.action-groups')).toBeNull();expect(screen.queryByRole('heading',{name:'Alex'})).toBeNull();
});
it('retains missing evidence controls and never turns owner text into executable markup',()=>{
 const view=render(<NotesDocument text={notes+'\n- **문서 확인** · Owner: <img src=x onerror=alert(1)> [C000003]'} onReference={vi.fn()} availableReferences={new Set(['S000001','N000001'])}/>);
 expect((screen.getByRole('button',{name:'근거 C000001 · 사용할 수 없음'}) as HTMLButtonElement).disabled).toBe(true);expect(view.container.querySelector('img,script,a')).toBeNull();
 expect(within(screen.getByRole('region',{name:'담당 미정'})).getByText(/Owner:/)).toBeTruthy();
});
it('keeps legacy semantic heading depth and omits filtering when everyone has one owner',()=>{
 render(<NotesDocument text={'### 할 일\n- **확인** · 담당자: 민수 [C000001]\n- **전송** · 담당자: 민수 [C000002]'}/>);
 expect(screen.getByRole('heading',{name:'민수',level:5})).toBeTruthy();expect(screen.queryByRole('combobox')).toBeNull();expect(screen.getByRole('status').textContent).toBe('2개의 할 일');
});
it('uses one filter across blank-separated action lists and stops grouping at the next heading',()=>{
 render(<NotesDocument text={'## Next Steps\n- **Review** · Owner: Alex [C000001]\n\n- **Ship** · Owner: Dana [C000002]\n\n## Other discussion\n- **Policy** · Owner: Ops [C000003]'}/>);
 expect(screen.getAllByRole('combobox',{name:'할 일 담당자'})).toHaveLength(1);expect(screen.queryByRole('heading',{name:'Ops'})).toBeNull();expect(screen.getByText(/Owner: Ops/)).toBeTruthy();
});
