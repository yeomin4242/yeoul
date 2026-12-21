import React,{useRef} from 'react';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {dialogTabStops,useDialogFocus} from './accessibility';
afterEach(cleanup);
it('keeps links and disclosures in the trap while excluding unavailable controls',()=>{
 const {container}=render(<section><details><summary>안내</summary><button>접힌 버튼</button></details><a href="#notes">회의록</a><fieldset disabled><button>불가</button></fieldset><button hidden>숨김</button><div style={{display:'none'}}><button>CSS 숨김</button></div><div inert><button>비활성</button></div><input type="hidden"/><button tabIndex={-1}>프로그램 포커스</button><button>닫기</button></section>);
 const root=container.firstElementChild as HTMLElement;
 expect(dialogTabStops(root).map(node=>node.textContent)).toEqual(['안내','회의록','닫기']);
 root.querySelector('details')!.open=true;
 expect(dialogTabStops(root).map(node=>node.textContent)).toEqual(['안내','접힌 버튼','회의록','닫기']);
});
it('wraps Shift+Tab to the last visible control and restores the opener',()=>{
 const close=vi.fn();const opener=document.createElement('button');document.body.append(opener);opener.focus();
 function Dialog(){const ref=useRef<HTMLElement>(null);useDialogFocus(ref,true,close);return <section ref={ref} tabIndex={-1}><button>처음</button><details><summary>마지막 안내</summary><input aria-label="접힌 입력"/></details></section>;}
 const view=render(<Dialog/>);expect(document.activeElement).toBe(screen.getByText('처음'));
 fireEvent.keyDown(document.activeElement!,{key:'Tab',shiftKey:true});expect(document.activeElement).toBe(screen.getByText('마지막 안내'));
 fireEvent.keyDown(document.activeElement!,{key:'Tab'});expect(document.activeElement).toBe(screen.getByText('처음'));
 fireEvent.keyDown(document.activeElement!,{key:'Escape'});expect(close).toHaveBeenCalledOnce();
 view.unmount();expect(document.activeElement).toBe(opener);opener.remove();
});
