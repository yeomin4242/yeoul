import React from 'react';
import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {afterEach,it,expect,vi} from 'vitest';
import {DesktopShortcuts} from './DesktopShortcuts';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>bridge);
afterEach(()=>{cleanup();bridge.invoke.mockReset();});
function open(){const details=screen.getByText('전역 단축키').closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));}
it('locks empty controls until async initialization succeeds and then edits loaded bindings',async()=>{
 let resolve!:(value:unknown)=>void;bridge.invoke.mockImplementation(()=>new Promise(r=>{resolve=r;}));render(<DesktopShortcuts/>);open();
 await waitFor(()=>expect(bridge.invoke).toHaveBeenCalledWith('shortcut_settings'));expect((screen.getByLabelText('자막 창 표시') as HTMLInputElement).disabled).toBe(true);const save=screen.getByRole('button',{name:'단축키 저장'}) as HTMLButtonElement;expect(save.disabled).toBe(true);fireEvent.click(save);expect(bridge.invoke).toHaveBeenCalledTimes(1);
 await act(async()=>resolve({show:'Ctrl+J',pause:'Ctrl+P',bookmark:'Ctrl+B'}));expect((screen.getByLabelText('자막 창 표시') as HTMLInputElement).value).toBe('Ctrl+J');expect(save.disabled).toBe(false);
});
it('keeps edit/save locked when initial settings cannot be loaded',async()=>{
 bridge.invoke.mockRejectedValue(new Error('read failed'));render(<DesktopShortcuts/>);open();await screen.findByRole('alert');expect((screen.getByLabelText('자막 창 표시') as HTMLInputElement).disabled).toBe(true);expect((screen.getByRole('button',{name:'단축키 저장'}) as HTMLButtonElement).disabled).toBe(true);expect(bridge.invoke).not.toHaveBeenCalledWith('configure_shortcuts',expect.anything());
});
