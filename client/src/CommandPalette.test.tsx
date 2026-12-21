import React,{useState} from 'react';
import {act,cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {CommandPalette,type AppCommand} from './CommandPalette';
afterEach(cleanup);
const command=(id:string,disabledReason?:string):AppCommand=>({id,title:id,keywords:id==='microphone'?['마이크','mic']:[],disabledReason,run:vi.fn()});
function Harness({commands,onSelect=()=>{}}:{commands:AppCommand[];onSelect?:(command:AppCommand)=>void}){const [open,setOpen]=useState(false);return <main className="window"><div className="meeting-surface"><button onClick={()=>setOpen(true)}>Open</button><input aria-label="Background"/></div>{open&&<CommandPalette commands={commands} onClose={()=>setOpen(false)} onSelect={item=>{onSelect(item);item.run();setOpen(false);}}/>}</main>;}
function open(){const button=screen.getByRole('button',{name:'Open'});button.focus();fireEvent.click(button);return screen.getByRole('combobox',{name:'명령 검색'});}
it('filters normalized Korean/English aliases and never executes a disabled-only result',()=>{
 const mic=command('microphone'),locked=command('meeting','Not recording');render(<Harness commands={[mic,locked]}/>);const input=open();
 fireEvent.change(input,{target:{value:'ＭＩＣ'}});expect(screen.getAllByRole('option')).toHaveLength(1);fireEvent.keyDown(input,{key:'Enter',isComposing:true});expect(mic.run).not.toHaveBeenCalled();fireEvent.keyDown(input,{key:'Enter'});expect(mic.run).toHaveBeenCalledOnce();
 const next=open();fireEvent.change(next,{target:{value:'meeting'}});expect(next.getAttribute('aria-activedescendant')).toBeNull();fireEvent.keyDown(next,{key:'Enter'});fireEvent.click(screen.getByRole('option'));expect(locked.run).not.toHaveBeenCalled();
 fireEvent.change(next,{target:{value:'nothing matches'}});expect(screen.getByRole('status').textContent).toBe('일치하는 명령 없음');expect(screen.queryByRole('option')).toBeNull();
});
it('keeps DOM focus in the search, skips unavailable actions and preserves keyboard selection across live rerenders',()=>{
 const a=command('first'),b=command('locked','Unavailable'),c=command('third');const view=render(<Harness commands={[a,b,c]}/>);const input=open();
 fireEvent.keyDown(input,{key:'ArrowDown'});expect(input.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option',{name:'third'}).id);expect(document.activeElement).toBe(input);
 view.rerender(<Harness commands={[{...a},{...b},{...c}]}/>);expect(input.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option',{name:'third'}).id);
 fireEvent.keyDown(input,{key:'ArrowDown'});expect(input.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option',{name:'first'}).id);fireEvent.keyDown(input,{key:'ArrowUp'});fireEvent.keyDown(input,{key:'Enter'});expect(c.run).toHaveBeenCalledOnce();expect(a.run).not.toHaveBeenCalled();expect(b.run).not.toHaveBeenCalled();
});
it('jumps to the first and last enabled command with Home and End keys',()=>{
 const a=command('first'),b=command('middle'),c=command('last'),d=command('locked','Unavailable');
 render(<Harness commands={[a,b,c,d]}/>);const input=open();
 fireEvent.keyDown(input,{key:'End'});expect(input.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option',{name:'last'}).id);
 fireEvent.keyDown(input,{key:'Home'});expect(input.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option',{name:'first'}).id);
});
it('traps Tab, prevents background focus and restores the opener after Escape',()=>{
 const {container}=render(<Harness commands={[command('first')]}/>);const input=open(),close=screen.getByRole('button',{name:'명령 찾기 닫기'});expect(document.activeElement).toBe(input);expect(container.querySelector('.meeting-surface')?.getAttribute('aria-hidden')).toBe('true');
 fireEvent.keyDown(input,{key:'Tab',shiftKey:true});expect(document.activeElement).toBe(close);fireEvent.keyDown(close,{key:'Tab'});expect(document.activeElement).toBe(input);
 act(()=>container.querySelector<HTMLInputElement>('[aria-label="Background"]')!.focus());expect(document.activeElement).toBe(input);fireEvent.keyDown(input,{key:'Escape'});expect(screen.queryByRole('dialog')).toBeNull();expect(document.activeElement).toBe(screen.getByRole('button',{name:'Open'}));expect(container.querySelector('.meeting-surface')?.hasAttribute('aria-hidden')).toBe(false);
});
