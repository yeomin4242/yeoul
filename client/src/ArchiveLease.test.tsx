import React,{useState} from 'react';
import {act,cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));
vi.mock('@tauri-apps/api/core',()=>({invoke:bridge.invoke}));
import {useArchiveLease} from './ArchiveLease';
const state=(version='one',retired:string[]=[])=>({source_version:version,retired_session_ids:retired});
const deferred=()=>{let resolve!:(v:unknown)=>void;return {promise:new Promise(r=>resolve=r),resolve};};
function Reader({enabled=true,sessions=['saved']}:{enabled?:boolean;sessions?:string[]}){
 const [result,setResult]=useState('');const lease=useArchiveLease(enabled,sessions,(s,changed)=>setResult(JSON.stringify({...s,changed})));
 return <><input aria-label="내 초안" defaultValue="KEEP DRAFT"/><output>{result}</output>{lease.error&&<p role="alert">{lease.error}</p>}<button onClick={lease.retry}>재시도</button></>;
}
async function flush(){await act(async()=>{await Promise.resolve();});}
beforeEach(()=>{vi.useFakeTimers();bridge.invoke.mockReset();bridge.invoke.mockResolvedValue(state());vi.spyOn(document,'visibilityState','get').mockReturnValue('visible');vi.spyOn(document,'hasFocus').mockReturnValue(true);});
afterEach(()=>{cleanup();vi.restoreAllMocks();vi.useRealTimers();});
it('holds the reader lease only while enabled and visible, then refreshes on focus',async()=>{
 const view=render(<Reader enabled={false}/>);await flush();expect(bridge.invoke).not.toHaveBeenCalled();view.rerender(<Reader/>);await flush();expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'retention_touch',session_ids:['saved']}});
 await act(async()=>{vi.advanceTimersByTime(20000);});expect(bridge.invoke).toHaveBeenCalledTimes(2);
 vi.spyOn(document,'hasFocus').mockReturnValue(false);await act(async()=>{vi.advanceTimersByTime(40000);});expect(bridge.invoke).toHaveBeenCalledTimes(2);
 vi.spyOn(document,'hasFocus').mockReturnValue(true);vi.spyOn(document,'visibilityState','get').mockReturnValue('hidden');await act(async()=>{vi.advanceTimersByTime(80000);});expect(bridge.invoke).toHaveBeenCalledTimes(2);
 vi.spyOn(document,'visibilityState','get').mockReturnValue('visible');fireEvent.focus(window);await flush();expect(bridge.invoke).toHaveBeenCalledTimes(3);
 view.unmount();await act(async()=>{vi.advanceTimersByTime(80000);});expect(bridge.invoke).toHaveBeenCalledTimes(3);
});
it('reports a changed source and retired sessions without changing the human draft',async()=>{
 render(<Reader/>);await flush();expect(screen.getByRole('status').textContent).toContain('"changed":false');
 fireEvent.change(screen.getByRole('textbox'),{target:{value:'UNSAVED MEMO'}});bridge.invoke.mockResolvedValue(state('two',['saved']));fireEvent.focus(window);await flush();expect(screen.getByRole('status').textContent).toContain('"changed":true');expect(screen.getByRole('status').textContent).toContain('saved');expect((screen.getByRole('textbox') as HTMLInputElement).value).toBe('UNSAVED MEMO');
});
it('drops a late reply after the displayed session scope changes',async()=>{
 const first=deferred();bridge.invoke.mockImplementation((_,args)=>args.request.session_ids[0]==='old'?first.promise:Promise.resolve(state('two')));const view=render(<Reader sessions={['old']}/>);view.rerender(<Reader sessions={['new']}/>);await flush();await act(async()=>first.resolve(state('one',['old'])));expect(screen.getByRole('status').textContent).toContain('two');expect(screen.getByRole('status').textContent).not.toContain('old');
});
it('fails closed on an unknown session in a response and recovers on explicit retry',async()=>{
 bridge.invoke.mockResolvedValue(state('one',['unrequested']));render(<Reader/>);await flush();expect(screen.getByRole('alert')).toBeTruthy();expect(screen.getByRole('status').textContent).toBe('');bridge.invoke.mockResolvedValue(state('two',['saved']));fireEvent.click(screen.getByRole('button'));await flush();expect(screen.queryByRole('alert')).toBeNull();expect(screen.getByRole('status').textContent).toContain('saved');
});
it('pages more than 1000 displayed sessions and checks one coherent source version',async()=>{
 const sessions=Array.from({length:1001},(_,i)=>'s'+i);bridge.invoke.mockImplementation((_,args)=>Promise.resolve(state('same',[args.request.session_ids[0]])));render(<Reader sessions={sessions}/>);await flush();expect(bridge.invoke.mock.calls.map(c=>c[1].request.session_ids.length)).toEqual([1000,1]);expect(screen.getByRole('status').textContent).toContain([...sessions].sort()[1000]);expect(screen.getByRole('status').textContent).toContain('s0');
});
it('evicts only requested deleted caption keys, including more than 1000 keys',async()=>{
 const keys=Array.from({length:1001},(_,i)=>'saved:u'+i);
 function Captions(){const [result,setResult]=useState('');useArchiveLease(true,['saved'],value=>setResult(JSON.stringify(value)),keys);return <output>{result}</output>;}
 bridge.invoke.mockImplementation((_,args)=>Promise.resolve({...state('same'),retired_caption_keys:[args.request.caption_keys[0]]}));render(<Captions/>);await flush();expect(bridge.invoke.mock.calls.map(c=>c[1].request.caption_keys.length)).toEqual([1000,1]);expect(screen.getByRole('status').textContent).toContain('saved:u0');expect(screen.getByRole('status').textContent).not.toContain('saved:u9"');
});

it('keeps the 20s refresh cadence as captions arrive, using the latest keys',async()=>{
 function Live({keys}:{keys:string[]}){useArchiveLease(true,['saved'],()=>{},keys);return null;}
 const view=render(<Live keys={['saved:first']}/>);await flush();expect(bridge.invoke).toHaveBeenCalledTimes(1);
 for(let i=0;i<10;i++){
  await act(async()=>{vi.advanceTimersByTime(1000);});
  view.rerender(<Live keys={['saved:first',`saved:latest-${i}`]}/>);await flush();
 }
 expect(bridge.invoke).toHaveBeenCalledTimes(1);
 await act(async()=>{vi.advanceTimersByTime(10000);});await flush();
 expect(bridge.invoke).toHaveBeenCalledTimes(2);
 expect(bridge.invoke.mock.calls[1][1].request.caption_keys).toEqual(['saved:first','saved:latest-9']);
});
it('does not abandon an in-flight coherent read on caption-only updates',async()=>{
 const first=deferred();bridge.invoke.mockReturnValue(first.promise);
 function Live({keys}:{keys:string[]}){const[result,setResult]=useState('');useArchiveLease(true,['saved'],value=>setResult(value.source_version),keys);return <output>{result}</output>;}
 const view=render(<Live keys={['saved:first']}/>);await flush();view.rerender(<Live keys={['saved:first','saved:second']}/>);await flush();
 expect(bridge.invoke).toHaveBeenCalledTimes(1);
 await act(async()=>first.resolve({...state('completed-read'),retired_caption_keys:[]}));await flush();
 expect(screen.getByRole('status').textContent).toBe('completed-read');
 fireEvent.focus(window);await flush();expect(bridge.invoke.mock.calls[1][1].request.caption_keys).toEqual(['saved:first','saved:second']);
});
it('immediately refreshes a changed session scope with its latest caption keys',async()=>{
 function Live({session,keys}:{session:string;keys:string[]}){useArchiveLease(true,[session],()=>{},keys);return null;}
 const view=render(<Live session="old" keys={['old:first']}/>);await flush();view.rerender(<Live session="new" keys={['new:first']}/>);await flush();
 expect(bridge.invoke).toHaveBeenCalledTimes(2);expect(bridge.invoke.mock.calls[1][1].request).toEqual({op:'retention_touch',session_ids:['new'],caption_keys:['new:first']});
});
