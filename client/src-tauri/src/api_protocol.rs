//! One contract is embedded by Python and Rust; generated TS declarations use it too.
use super::*;
use std::sync::atomic::AtomicU64;
const RAW:&str=include_str!("../../../config/api-contract.json");
static SERIAL:AtomicU64=AtomicU64::new(0);
pub(super) fn contract()->&'static Value {static DATA:OnceLock<Value>=OnceLock::new();DATA.get_or_init(||serde_json::from_str(RAW).expect("valid API contract"))}
pub(super) fn version()->u64 {contract()["x-api-version"].as_u64().unwrap()}
pub(super) fn supports(op:&str)->bool{contract()["x-operations"].get(op).is_some()}
pub(super) fn identity()->String{let now=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos();format!("r{:x}-{:x}-{:x}",std::process::id(),now,SERIAL.fetch_add(1,Ordering::Relaxed))}
pub(super) fn decorate(mut value:Value)->Value{
 if value.is_object(){if value.get("api_version").is_none(){value["api_version"]=json!(version());}if value.get("request_id").is_none(){value["request_id"]=json!(identity());}}
 value
}
#[derive(Debug,Clone,Serialize)]
pub(super) struct ApiFailure {pub error:String,pub code:String,pub request_id:String,pub api_version:u64,pub retryable:bool}
impl ApiFailure{
 pub(super) fn new(code:&str,message:impl Into<String>,id:&str)->Self{Self{error:message.into(),code:code.into(),request_id:id.into(),api_version:version(),retryable:contract()["x-errors"][code]["retryable"].as_bool().unwrap_or(false)}}
 pub(super) fn from_response(v:&Value,id:&str)->Self{let code=v["code"].as_str().filter(|c|contract()["x-errors"].get(*c).is_some()).unwrap_or("internal_error");Self::new(code,v["error"].as_str().unwrap_or("요청을 처리하지 못했습니다."),id)}
}
impl std::fmt::Display for ApiFailure{fn fmt(&self,f:&mut std::fmt::Formatter<'_>)->std::fmt::Result{write!(f,"{}",self.error)}}
impl From<String> for ApiFailure{fn from(s:String)->Self{Self::new("transport_error",s,&identity())}}
impl From<&str> for ApiFailure{fn from(s:&str)->Self{Self::from(s.to_owned())}}
impl From<ApiFailure> for String{fn from(e:ApiFailure)->Self{e.error}}
pub(super) fn verify(v:&Value,id:&str)->Result<(),ApiFailure>{
 // Older servers have no envelope version. Only that explicit legacy path omits IDs.
 if v.get("api_version").is_none(){return Ok(())}
 if v["api_version"].as_u64()!=Some(version()){return Err(ApiFailure::new("unsupported_version","앱과 서버의 API 버전이 다릅니다. 업데이트해 주세요.",id))}
 if v["request_id"].as_str()!=Some(id){return Err(ApiFailure::new("protocol_error","서버 응답의 요청 번호가 다릅니다.",id))}
 Ok(())
}
#[cfg(test)]mod tests{
 use super::*;
 #[test]fn contract_operations_and_traces_are_bound(){assert!(supports("list_page"));assert!(!supports("made_up"));let a=decorate(json!({"op":"get"}));let b=decorate(json!({"op":"get"}));assert_ne!(a["request_id"],b["request_id"]);let id=a["request_id"].as_str().unwrap();assert!(verify(&json!({"api_version":version(),"request_id":id}),id).is_ok());assert_eq!(verify(&json!({"api_version":version(),"request_id":"other"}),id).unwrap_err().code,"protocol_error");assert_eq!(verify(&json!({"api_version":99,"request_id":id}),id).unwrap_err().code,"unsupported_version");assert!(verify(&json!({"ok":true}),id).is_ok());}
 #[test]fn remote_errors_retain_codes_and_ids(){let e=ApiFailure::from_response(&json!({"error":"기록이 변경되었습니다.","code":"stale_cursor"}),"req1");assert_eq!(e.code,"stale_cursor");assert_eq!(e.request_id,"req1");assert!(!e.retryable);assert_eq!(serde_json::to_value(e).unwrap()["api_version"],version());}
}
