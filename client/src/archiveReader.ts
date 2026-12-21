import {API_VERSION,type ApiPage,type ApiRequest} from './api.generated';
import {ApiRequestError} from './api';
import type {MeetingDetail,MeetingSummary} from './MeetingLibrary';
export type Section='captions'|'snapshots'|'review'|'recovered';
export interface PageAt {session_id:string;source:string;sample:number}
export interface PageState {source_version:string;totals:Record<Section,number>;cursors:Record<Section,string|null>}
export interface PagedMeeting extends MeetingDetail {page_state?:PageState}
type Read=(request:ApiRequest)=>Promise<unknown>;
const fields={captions:'captions',snapshots:'snapshots',review:'review_items',recovered:'recovered_segments'} as const;
export class ArchiveReader {
 private discovery?:Promise<boolean>;
 constructor(private read:Read){}
 private call<T>(request:ApiRequest):Promise<T>{return this.read(request) as Promise<T>;}
 private supported(){
  return this.discovery??=this.call<{api_version?:number;features?:string[]}>({op:'capabilities'}).then(v=>{
   if(v?.api_version!==undefined&&v.api_version!==API_VERSION)throw new ApiRequestError('앱과 서버의 API 버전이 다릅니다. 업데이트해 주세요.','unsupported_version','',false);
   return v?.api_version===API_VERSION&&v.features?.includes('archive-pages')===true;
  }).catch(cause=>{
   // Only explicit legacy unsupported-operation replies (or legacy mock envelope) fall back.
   if(cause instanceof ApiRequestError){if(cause.code==='unsupported_operation')return false;throw cause;}
   throw cause;
  });
 }
 async list(query:string,filters:Record<string,unknown>,cursor?:string|null):Promise<ApiPage<MeetingSummary>>{
  if(await this.supported())return this.checked<MeetingSummary>(await this.call({op:'list_page',query,...(Object.keys(filters).length?{filters}:{}),...(cursor?{cursor}:{}),page_size:50}));
  const items=await this.call<MeetingSummary[]>({op:'list',query,...(Object.keys(filters).length?{filters}:{})});
  return {items,next_cursor:null,source_version:'legacy',total:items.length};
 }
 async meeting(identity:string):Promise<PagedMeeting>{
  if(!await this.supported())return this.call({op:'get',meeting_id:identity});
  for(let attempt=0;attempt<2;attempt++){
   try{
    const header=await this.call<PagedMeeting>({op:'meeting_header',meeting_id:identity});
    if(header.id!==identity||!header.page_state||typeof header.page_state.source_version!=='string')throw new ApiRequestError('기록 페이지 응답을 확인하지 못했습니다.','protocol_error','',false);
    const version=header.page_state.source_version;
    const sections=Object.keys(fields)as Section[];
    const pages=await Promise.all(sections.map(section=>this.page(identity,section,version)));
    const result={...header,page_state:{...header.page_state,cursors:{}as Record<Section,string|null>}};
    sections.forEach((section,i)=>{Object.assign(result,{[fields[section]]:pages[i].items});result.page_state.cursors[section]=pages[i].next_cursor;});
    return result;
   }catch(cause){if(attempt===0&&cause instanceof ApiRequestError&&cause.code==='stale_cursor')continue;throw cause;}
  }
  throw new Error('기록을 불러오지 못했습니다.');
 }
 private checked<T>(page:ApiPage<T>):ApiPage<T>{
  if(!page||!Array.isArray(page.items)||page.items.length>100||typeof page.source_version!=='string'||!Number.isSafeInteger(page.total)||page.total<0||(page.next_cursor!==null&&typeof page.next_cursor!=='string'))throw new ApiRequestError('기록 페이지 응답 형식이 다릅니다.','protocol_error','',false);
  return page;
 }
 async page<T>(identity:string,section:Section,version:string,cursor?:string|null,reference?:string,at?:PageAt):Promise<ApiPage<T>>{
  const page=this.checked<T>(await this.call({op:'meeting_page',meeting_id:identity,section,source_version:version,page_size:50,...(cursor?{cursor}:{}),...(reference?{reference}:{}),...(at?{at}:{})}));
  if(page.source_version!==version)throw new ApiRequestError('기록이 변경되었습니다. 다시 불러와 주세요.','stale_cursor','',false);
  return page;
 }
}
export function appendSection(current:PagedMeeting,section:Section,page:ApiPage<unknown>,anchored=false):PagedMeeting{
 if(current.page_state?.source_version!==page.source_version)return current;
 const field=fields[section];const prior=current[field]??[];
 const key=(item:unknown)=>{const v=item as {id?:string;segment_id?:string};return v.id??v.segment_id;};
 const items=[...prior],indexes=new Map(items.map((item,i)=>[key(item),i]));
 for(const value of page.items){const index=indexes.get(key(value));if(index!==undefined)items[index]=value as never;else{indexes.set(key(value),items.length);items.push(value as never);}}
 if(section==='captions')items.sort((a,b)=>{const x=a as {session_ordinal?:number;start_sample:number;source:string;id:string},y=b as typeof x;return (x.session_ordinal??0)-(y.session_ordinal??0)||x.start_sample-y.start_sample||x.source.localeCompare(y.source)||x.id.localeCompare(y.id);});
 return {...current,[field]:items,page_state:{...current.page_state,cursors:{...current.page_state!.cursors,...(!anchored?{[section]:page.next_cursor}:{})}}};
}
