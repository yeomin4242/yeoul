import React,{StrictMode} from 'react';
import {render,screen,fireEvent,waitFor,cleanup} from '@testing-library/react';
import {afterEach,it,expect,vi} from 'vitest';
import {MeetingReview} from './MeetingReview';
import {emptyAnnotations} from './annotations';
import type {MeetingDetail} from './MeetingLibrary';
const bridge=vi.hoisted(()=>({invoke:vi.fn()}));vi.mock('@tauri-apps/api/core',()=>bridge);
afterEach(()=>{cleanup();bridge.invoke.mockReset();});
const meeting:MeetingDetail={id:'m',title:'Fixture',languages:['ko','en'],notices:[],started_at:1,ended_at:2,status:'completed',caption_count:0,notes:null,captions:[],review_items:[{id:'C000001',kind:'translation',caption_id:'C000001',session_id:'b',session_ordinal:1,source:'mic',start_sample:16000,end_sample:32000,source_hash:'source-hash',text:'Fixed source',retry_eligible:true}]};
it('navigates original evidence and shows a separate retry after StrictMode effect replay',async()=>{
 const updated=vi.fn(),jump=vi.fn();bridge.invoke.mockResolvedValue({...meeting,review_items:[{...meeting.review_items![0],retry_translation:'Review translation'}]});
 render(<StrictMode><MeetingReview meeting={meeting} disabled={false} onJump={jump} onUpdated={updated}/></StrictMode>);
 fireEvent.click(screen.getByRole('button',{name:/번역 확인 · 연결 2 · 마이크 · 00:01/}));expect(jump).toHaveBeenCalledWith(expect.objectContaining(meeting.review_items![0]));
 fireEvent.click(screen.getByRole('button',{name:'번역 다시 시도'}));await waitFor(()=>expect(updated).toHaveBeenCalledOnce());
 expect(bridge.invoke).toHaveBeenCalledWith('library_request',{request:{op:'review_retry',meeting_id:'m',caption_id:'C000001',source_hash:'source-hash'}});expect(meeting.review_items![0].text).toBe('Fixed source');
});
it('does not expose retry for gaps or bookmarks and blocks mutations when unavailable',()=>{
 render(<MeetingReview meeting={{...meeting,review_items:[{...meeting.review_items![0],id:'gap',kind:'gap',retry_eligible:false}]}} disabled onJump={()=>{}} onUpdated={()=>{}}/>);expect(screen.queryByRole('button',{name:'번역 다시 시도'})).toBeNull();expect((screen.getByRole('button',{name:/오디오 누락/}) as HTMLButtonElement).disabled).toBe(true);
});

it('reflects local bookmark changes without requiring a detail reload',()=>{
 const caption:MeetingDetail['captions'][number]={language:'en',target_language:'ko',translation:'',status:'ok',id:'C2',key:'s:u',session_id:'s',source:'mic',start_sample:0,end_sample:1,text:'Marked source',parts:[]};
 const view=render(<MeetingReview meeting={{...meeting,captions:[caption],review_items:[],annotations:{...emptyAnnotations(),bookmarks:['s:u']}}} disabled={false} onJump={()=>{}} onUpdated={()=>{}}/>);expect(screen.getByRole('button',{name:/중요 표시 · 연결 1/})).toBeTruthy();
 view.rerender(<MeetingReview meeting={{...meeting,captions:[caption],review_items:[],annotations:{...emptyAnnotations(),bookmarks:[]}}} disabled={false} onJump={()=>{}} onUpdated={()=>{}}/>);expect(screen.queryByRole('button',{name:/중요 표시 · 연결 1/})).toBeNull();
});
