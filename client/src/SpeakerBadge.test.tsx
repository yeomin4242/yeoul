import React,{useState} from 'react';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {SpeakerBadge} from './SpeakerBadge';
import {MeetingWorkbench,type ToolRequest} from './MeetingWorkbench';
import {MeetingTools} from './MeetingTools';
import {emptyAnnotations} from './annotations';
vi.mock('@tauri-apps/api/core',()=>({invoke:vi.fn(async()=>undefined)}));
afterEach(cleanup);
it('uses the number as the action and preserves aliases and provisional status in its accessible name',()=>{
 const manage=vi.fn();render(<SpeakerBadge speaker={{id:9,label:'지수 · 화자 9'}} provisional onManage={manage}/>);
 const badge=screen.getByRole('button',{name:'지수 · 화자 9 · 추정 관리'});fireEvent.click(badge);expect(manage).toHaveBeenCalledWith(badge);expect(badge.textContent).toBe('지수 · 화자 9추정');expect(badge.classList.contains('provisional')).toBe(true);
});
it('keeps unknown and read-only or repeated voices noninteractive',()=>{
 const view=render(<SpeakerBadge speaker={{id:null,label:'여러 목소리'}} onManage={vi.fn()}/>);expect(screen.queryByRole('button')).toBeNull();expect(screen.getByRole('img',{name:'여러 목소리'})).toBeTruthy();
 view.rerender(<SpeakerBadge speaker={{id:1,label:'화자 1'}}/>);expect(screen.queryByRole('button')).toBeNull();expect(screen.getByRole('img',{name:'화자 1'})).toBeTruthy();
});
function DirectControl(){
 const [request,setRequest]=useState<(ToolRequest&{speakerNumber:number})|undefined>();
 return <><SpeakerBadge speaker={{id:2,label:'화자 2'}} onManage={opener=>setRequest(previous=>({tool:'memo',sequence:(previous?.sequence??0)+1,speakerNumber:2,returnFocus:opener}))}/><MeetingWorkbench openRequest={request} memo={panel=><MeetingTools scope={{key:'test',sessionId:'test',persistent:false}} state={emptyAnnotations()} captions={[1,2].map(number=>({key:'s:'+number,number,text:'turn',time:'00:01'}))} update={async()=>emptyAnnotations()} onJump={()=>{}} panel={panel} openRequest={request?{tab:'speakers',sequence:request.sequence,speakerNumber:request.speakerNumber}:undefined}/>} compose={()=><textarea aria-label="draft"/>}/></>;
}
it('opens the chosen speaker directly, restores that badge on Escape, and can reopen the same person',async()=>{
 render(<DirectControl/>);const badge=screen.getByRole('button',{name:'화자 2 관리'});fireEvent.click(badge);
 await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole('textbox',{name:'화자 2 이름'})));
 fireEvent.keyDown(document.activeElement!,{key:'Escape'});expect(document.activeElement).toBe(badge);expect(screen.queryByRole('textbox',{name:'화자 2 이름'})).toBeNull();
 fireEvent.click(badge);await waitFor(()=>expect(document.activeElement).toBe(screen.getByRole('textbox',{name:'화자 2 이름'})));
 fireEvent.click(screen.getByRole('button',{name:'도구 닫기'}));expect(document.activeElement).toBe(badge);
});
it('does not steal focus if the requested tool closes before its deferred focus runs',async()=>{
 render(<DirectControl/>);const badge=screen.getByRole('button',{name:'화자 2 관리'});fireEvent.click(badge);fireEvent.click(screen.getByRole('button',{name:'도구 닫기'}));
 await new Promise(resolve=>setTimeout(resolve,10));expect(document.activeElement).toBe(badge);
});
