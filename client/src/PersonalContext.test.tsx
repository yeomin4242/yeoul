import React,{useState} from 'react';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {PersonalContextSettings,PersonalContextSnapshot,emptyPersonalContext} from './PersonalContext';
afterEach(cleanup);
function Form(){const [value,setValue]=useState(emptyPersonalContext);return <PersonalContextSettings value={value} locked={false} onChange={setValue}/>;}
it('keeps optional fields hidden until enabled and preserves the local draft when switched off',()=>{
 render(<Form/>);fireEvent.click(screen.getByText('내 정보',{selector:'summary'}));expect(screen.queryByRole('textbox')).toBeNull();
 fireEvent.click(screen.getByRole('checkbox',{name:'회의록 정리에 참고'}));fireEvent.change(screen.getByRole('textbox',{name:'내 정보 이름'}),{target:{value:'Alex'}});
 fireEvent.click(screen.getByRole('checkbox',{name:'회의록 정리에 참고'}));expect(screen.queryByRole('textbox')).toBeNull();fireEvent.click(screen.getByRole('checkbox',{name:'회의록 정리에 참고'}));expect((screen.getByRole('textbox',{name:'내 정보 이름'}) as HTMLInputElement).value).toBe('Alex');
});
it('locks the current meeting and never infers a real speaker from the profile',()=>{
 const change=vi.fn();render(<PersonalContextSettings value={{...emptyPersonalContext,enabled:true,name:'Alex'}} locked onChange={change}/>);fireEvent.click(screen.getByText('내 정보',{selector:'summary'}));expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(true);expect((screen.getByRole('textbox',{name:'내 정보 이름'}) as HTMLInputElement).disabled).toBe(true);expect(change).not.toHaveBeenCalled();
});
it('shows the frozen profile as optional context and treats its text literally',()=>{
 const view=render(<PersonalContextSnapshot value={null}/>);expect(view.container.textContent).toBe('');view.rerender(<PersonalContextSnapshot value={{...emptyPersonalContext,enabled:true,name:'<script>alert(1)</script>',focus:'Performance metrics'}}/>);fireEvent.click(screen.getByText('회의 시작 때 저장한 내 정보'));expect(screen.getByText('<script>alert(1)</script>')).toBeTruthy();expect(view.container.querySelector('script')).toBeNull();fireEvent.click(screen.getByRole('button',{name:'내 정보 사용 범위'}));expect(screen.getByText(/발언·참석·담당자의 근거가 아닙니다/)).toBeTruthy();
});
