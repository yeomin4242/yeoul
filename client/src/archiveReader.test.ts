import {describe,it,expect,vi} from 'vitest';
import {ArchiveReader,appendSection} from './archiveReader';
import {ApiRequestError,apiFailure} from './api';
const header={id:'meeting',title:'Meeting',captions:[],snapshots:[],review_items:[],recovered_segments:[],caption_count:101,page_state:{source_version:'v1',totals:{captions:101,snapshots:0,review:0,recovered:0}}};
describe('versioned archive reads',()=>{
 it('loads bounded sections, appends without duplicates and preserves the sequential cursor on reference seek',async()=>{
  const read=vi.fn(async(v)=>v.op==='capabilities'?{api_version:2,features:['archive-pages']}:v.op==='meeting_header'?header:{items:v.section==='captions'?[{id:'C000001',start_sample:0,source:'mic'}]:[],source_version:'v1',next_cursor:v.section==='captions'?'next':null,total:v.section==='captions'?101:0});
  const reader=new ArchiveReader(read);const meeting=await reader.meeting('meeting');expect(meeting.captions.length).toBe(1);expect(meeting.page_state?.cursors.captions).toBe('next');expect(read.mock.calls.every(([v])=>!['get','list'].includes(v.op))).toBe(true);
  const page={items:[{id:'C000001',start_sample:0,source:'mic'},{id:'C000100',start_sample:100,source:'mic'}],source_version:'v1',next_cursor:'end',total:101};
  const next=appendSection(meeting,'captions',page,true);expect(next.captions.map(c=>c.id)).toEqual(['C000001','C000100']);expect(next.page_state?.cursors.captions).toBe('next');expect(appendSection(next,'captions',{...page,source_version:'old'})).toBe(next);
 });
 it('retries a changed snapshot once and rejects mixed versions',async()=>{
  let changes=0;const read=vi.fn(async(v)=>{if(v.op==='capabilities')return{api_version:2,features:['archive-pages']};if(v.op==='meeting_header'){changes++;return{...header,page_state:{...header.page_state,source_version:`v${changes}`}};}if(v.source_version==='v1')throw new ApiRequestError('changed','stale_cursor','r1',false);return{items:[],source_version:'v2',next_cursor:null,total:0};});
  const result=await new ArchiveReader(read).meeting('meeting');expect(result.page_state?.source_version).toBe('v2');expect(changes).toBe(2);
 });
 it('falls back only for a legacy server and exposes typed failures',async()=>{
  const read=vi.fn(async(v)=>{if(v.op==='capabilities')throw new ApiRequestError('unsupported','unsupported_operation','r1',false);return[];});const page=await new ArchiveReader(read).list('',{});expect(page.source_version).toBe('legacy');expect(read).toHaveBeenLastCalledWith({op:'list',query:''});
  const failed=new ArchiveReader(vi.fn().mockRejectedValue(new ApiRequestError('offline','transport_error','r2',true)));await expect(failed.list('',{})).rejects.toMatchObject({code:'transport_error',requestId:'r2'});
  const error=apiFailure({error:'newer edit',code:'conflict',request_id:'r3',retryable:false});expect(error).toBeInstanceOf(Error);expect(String(error)).toBe('newer edit');
 });
 it('rejects an incompatible server version before reading records',async()=>{
  const read=vi.fn(async()=>({api_version:99,features:['archive-pages']}));await expect(new ArchiveReader(read).list('',{})).rejects.toMatchObject({code:'unsupported_version'});expect(read).toHaveBeenCalledTimes(1);
 });
});
