import {invoke as nativeInvoke, type InvokeArgs} from '@tauri-apps/api/core';
import type {ApiErrorCode} from './api.generated';
export class ApiRequestError extends Error {
  constructor(message:string, public readonly code:ApiErrorCode, public readonly requestId:string, public readonly retryable:boolean) {super(message);this.name='ApiRequestError';}
  toString(){return this.message;}
}
export function apiFailure(cause:unknown):unknown {
  if(cause&&typeof cause==='object'&&'error'in cause&&'code'in cause){const e=cause as {error:unknown;code:ApiErrorCode;request_id?:string;retryable?:boolean};if(typeof e.error==='string')return new ApiRequestError(e.error,e.code,e.request_id??'',e.retryable===true);}
  return cause;
}
export async function invoke<T>(command:string,args?:InvokeArgs):Promise<T>{
  try{return await (args===undefined?nativeInvoke<T>(command):nativeInvoke<T>(command,args));}catch(cause){throw apiFailure(cause);}
}
