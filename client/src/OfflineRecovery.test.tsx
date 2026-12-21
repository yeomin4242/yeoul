import React from 'react';
import {render,screen,fireEvent,waitFor,cleanup} from '@testing-library/react';
import {afterEach,it,expect,vi} from 'vitest';
import {OfflineRecovery} from './OfflineRecovery';
const bridge=vi.hoisted(()=>({invoke:vi.fn(),listen:vi.fn().mockResolvedValue(()=>{})}));vi.mock('@tauri-apps/api/core',()=>bridge);vi.mock('@tauri-apps/api/event',()=>({listen:bridge.listen}));
afterEach(()=>{cleanup();bridge.invoke.mockReset();});
const item={meeting_id:'m',segment_id:'encrypted-segment',source:'system',created_at:1,duration_s:5};
it('lists only when opened and explicitly recovers by ID without webview PCM',async()=>{
 bridge.invoke.mockImplementation((name)=>Promise.resolve(name==='offline_recovery_list'?{items:[item],expired:0,unreadable:0}:{}));const recovered=vi.fn();render(<OfflineRecovery active={false} onRecovered={recovered}/>);expect(bridge.invoke).not.toHaveBeenCalled();const details=screen.getByLabelText('로컬 오프라인 음성 복구 (0)').closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));
 fireEvent.click(await screen.findByRole('button',{name:'이 음성 복구'}));await waitFor(()=>expect(recovered).toHaveBeenCalledWith('m'));expect(bridge.invoke).toHaveBeenCalledWith('offline_recovery_action',{segmentId:'encrypted-segment',discard:false});
});
it('keeps recovery inaccessible while a meeting is active',async()=>{
 bridge.invoke.mockResolvedValue({items:[item],expired:0,unreadable:0});render(<OfflineRecovery active/>);const details=screen.getByLabelText('로컬 오프라인 음성 복구 (0)').closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));expect((await screen.findByRole('button',{name:'이 음성 복구'}) as HTMLButtonElement).disabled).toBe(true);expect((screen.getByRole('button',{name:'이 음성 폐기'}) as HTMLButtonElement).disabled).toBe(true);
});
it('formats offline segments of one minute or longer in minutes and seconds',async()=>{
 bridge.invoke.mockResolvedValue({items:[{...item,duration_s:125}],expired:0,unreadable:0});render(<OfflineRecovery active={false}/>);
 const details=screen.getByLabelText('로컬 오프라인 음성 복구 (0)').closest('details')!;details.open=true;fireEvent(details,new Event('toggle'));
 expect(await screen.findByText(/2분 5초/)).toBeTruthy();
});
