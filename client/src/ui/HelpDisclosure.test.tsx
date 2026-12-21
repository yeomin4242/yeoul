import React,{useRef,useState} from 'react';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {HelpDisclosure} from './HelpDisclosure';
import {useDialogFocus} from '../accessibility';
afterEach(cleanup);
it('opens separate help, traps focus, closes with Escape and returns to its icon',()=>{
 const view=render(<main className="window"><HelpDisclosure label="기록 안내"><p>도움말 본문</p><a href="#guide">자세히</a></HelpDisclosure></main>);
 const trigger=screen.getByRole('button',{name:'기록 안내'});
 expect(screen.queryByText('도움말 본문')).toBeNull();
 fireEvent.click(trigger);
 const dialog=screen.getByRole('dialog',{name:'기록 안내'}),close=screen.getByRole('button',{name:'도움말 닫기'});
 expect(trigger.getAttribute('aria-expanded')).toBe('true');
 expect(dialog.contains(trigger)).toBe(false);
 expect(dialog.parentElement).toBe(view.container.querySelector('main'));
 expect(document.activeElement).toBe(close);
 fireEvent.keyDown(close,{key:'Tab',shiftKey:true});expect(document.activeElement).toBe(screen.getByRole('link'));
 fireEvent.keyDown(document.activeElement!,{key:'Tab'});expect(document.activeElement).toBe(close);
 fireEvent.keyDown(close,{key:'Escape'});
 expect(screen.queryByRole('dialog')).toBeNull();expect(screen.queryByText('도움말 본문')).toBeNull();
 expect(document.activeElement).toBe(trigger);expect(trigger.getAttribute('aria-expanded')).toBe('false');
 expect(trigger.closest('[inert],[aria-hidden=true]')).toBeNull();
});
it('does not close the parent modal or steal focus when help is above it',()=>{
 const parentClosed=vi.fn();
 function Parent(){const ref=useRef<HTMLDialogElement>(null),[open,setOpen]=useState(true);useDialogFocus(ref,open,()=>{parentClosed();setOpen(false);});return <main className="window">{open&&<dialog ref={ref} aria-label="기록 설정"><button>부모 닫기</button><HelpDisclosure label="기록 안내"><p>안내 본문</p></HelpDisclosure></dialog>}</main>;}
 render(<Parent/>);const parent=screen.getByRole('dialog',{name:'기록 설정'}),trigger=screen.getByRole('button',{name:'기록 안내'});
 fireEvent.click(trigger);const close=screen.getByRole('button',{name:'도움말 닫기'});
 expect(document.activeElement).toBe(close);expect(parent.getAttribute('aria-hidden')).toBe('true');
 fireEvent.keyDown(close,{key:'Tab',shiftKey:true});expect(document.activeElement).toBe(screen.getByRole('region',{name:'기록 안내 내용'}));
 fireEvent.keyDown(document.activeElement!,{key:'Escape'});
 expect(parentClosed).not.toHaveBeenCalled();expect(screen.getByRole('dialog',{name:'기록 설정'})).toBe(parent);
 expect(document.activeElement).toBe(trigger);expect(parent.hasAttribute('aria-hidden')).toBe(false);expect(parent.inert).toBe(false);
 fireEvent.keyDown(trigger,{key:'Escape'});expect(parentClosed).toHaveBeenCalledOnce();
});
it('closes through the close button and releases inert state when its owner unmounts',()=>{
 const outside=document.createElement('button');document.body.append(outside);
 const view=render(<HelpDisclosure label="위치 안내"><p>이동하는 방법</p></HelpDisclosure>);
 fireEvent.click(screen.getByRole('button',{name:'위치 안내'}));
 fireEvent.click(screen.getByRole('button',{name:'도움말 닫기'}));expect(document.activeElement).toBe(screen.getByRole('button',{name:'위치 안내'}));
 fireEvent.click(screen.getByRole('button',{name:'위치 안내'}));view.unmount();expect(outside.inert).toBe(false);expect(outside.hasAttribute('aria-hidden')).toBe(false);expect(screen.queryByRole('dialog')).toBeNull();outside.remove();
});
it('closes on backdrop click outside dialog bounds and ignores Escape during IME composition',()=>{
 render(<main className="window"><HelpDisclosure label="단축키 안내"><p>본문</p></HelpDisclosure></main>);
 fireEvent.click(screen.getByRole('button',{name:'단축키 안내'}));
 const dialog=screen.getByRole('dialog',{name:'단축키 안내'}) as HTMLDialogElement;
 vi.spyOn(dialog,'getBoundingClientRect').mockReturnValue({left:100,top:100,right:400,bottom:300,width:300,height:200,x:100,y:100,toJSON:()=>({})});
 fireEvent.keyDown(dialog,{key:'Escape',isComposing:true});
 expect(screen.getByRole('dialog',{name:'단축키 안내'})).toBe(dialog);
 fireEvent.click(dialog,{clientX:200,clientY:200});
 expect(screen.getByRole('dialog',{name:'단축키 안내'})).toBe(dialog);
 fireEvent.click(dialog,{clientX:10,clientY:10});
 expect(screen.queryByRole('dialog')).toBeNull();
});
