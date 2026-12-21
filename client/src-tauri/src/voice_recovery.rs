//! Private transport cache: one opaque frame, owned by one run_connection call.
//! Intentionally no Serialize/Debug implementation and no settings/file access.
use serde_json::Value;
const MAX_TOKEN:usize=14*1024*1024;
#[derive(Default)]
pub(super) struct VoiceRecoveryCache {
    token:Option<String>,
    session:Option<String>,
    last_sequence:u64,
    unavailable:bool,
}
impl VoiceRecoveryCache {
    pub(super) fn token(&self)->Option<&str>{self.token.as_deref()}
    pub(super) fn clear(&mut self){self.token=None;}
    pub(super) fn begin(&mut self,event:&Value){
        self.session=event["session_id"].as_str().filter(|s|!s.is_empty()&&s.len()<=128).map(str::to_owned);
        self.last_sequence=0;self.unavailable=false;
        if !matches!(event["speaker_continuity"].as_str(),Some("resumed"|"recovered")){self.clear();}
    }
    pub(super) fn acknowledgement<'a>(&self,event:&'a Value,meeting:&str)->Option<&'a str>{
        if self.token.is_none()||event["token"].as_str()!=self.token()||event["status"]!="ready"||event["session_id"].as_str()!=self.session.as_deref()||event["logical_meeting_id"].as_str()!=Some(meeting)||event["event_seq"].as_u64()!=Some(self.last_sequence){return None;}
        event["checkpoint_id"].as_str().filter(|s|s.len()==32&&s.bytes().all(|c|c.is_ascii_hexdigit()&& !c.is_ascii_uppercase()))
    }
    // true requests a sanitized warning, never forwarding the private frame.
    pub(super) fn observe(&mut self,event:&Value,meeting:&str)->bool {
        if self.session.is_none()||event["session_id"].as_str()!=self.session.as_deref()||event["logical_meeting_id"].as_str()!=Some(meeting){return false;}
        let Some(sequence)=event["event_seq"].as_u64().filter(|s|*s>self.last_sequence) else{return false;};
        match event["status"].as_str(){
            Some("ready")=>{
                let Some(token)=event["token"].as_str().filter(|s|!s.is_empty()&&s.len()<=MAX_TOKEN&&s.bytes().all(|c|c.is_ascii_alphanumeric()||matches!(c,b'_'|b'-'|b'=')))else{return false;};
                self.last_sequence=sequence;self.token=Some(token.to_owned());self.unavailable=false;false
            },
            Some("unavailable")=>{self.last_sequence=sequence;self.clear();let first=!self.unavailable;self.unavailable=true;first},
            _=>false,
        }
    }
}

#[cfg(test)]
mod tests {
 use super::*;
 use serde_json::json;
 fn frame(seq:u64,session:&str,token:&str)->Value{json!({"session_id":session,"logical_meeting_id":"meeting","event_seq":seq,"status":"ready","token":token})}
 #[test]
 fn only_current_session_monotone_private_frames_are_retained(){
  let mut cache=VoiceRecoveryCache::default();cache.observe(&frame(1,"s","before"),"meeting");assert!(cache.token().is_none());
  cache.begin(&json!({"session_id":"s","speaker_continuity":"new"}));cache.observe(&frame(3,"s","valid"),"meeting");assert_eq!(cache.token(),Some("valid"));
  for bad in [frame(2,"s","older"),frame(4,"old","wrongsession"),frame(5,"s","bad space")]{cache.observe(&bad,"meeting");assert_eq!(cache.token(),Some("valid"));}
  cache.observe(&frame(6,"s","wrongmeeting"),"other");assert_eq!(cache.token(),Some("valid"));
  cache.begin(&json!({"session_id":"next","speaker_continuity":"recovered"}));assert_eq!(cache.token(),Some("valid"));cache.observe(&frame(1,"next","newtoken"),"meeting");assert_eq!(cache.token(),Some("newtoken"));
  let unavailable=json!({"session_id":"next","logical_meeting_id":"meeting","event_seq":2,"status":"unavailable"});assert!(cache.observe(&unavailable,"meeting"));assert!(cache.token().is_none());let mut again=unavailable;again["event_seq"]=json!(3);assert!(!cache.observe(&again,"meeting"));
  cache.observe(&frame(4,"next","readyagain"),"meeting");cache.begin(&json!({"session_id":"reset","speaker_continuity":"reset"}));assert!(cache.token().is_none());
 }
 #[test]
 fn oversize_and_unbound_frames_cannot_allocate_the_retained_cache(){
  let mut cache=VoiceRecoveryCache::default();cache.begin(&json!({"speaker_continuity":"recovered"}));cache.observe(&json!({"logical_meeting_id":"meeting","event_seq":1,"status":"ready","token":"unbound"}),"meeting");assert!(cache.token().is_none());
  cache.begin(&json!({"session_id":"s"}));cache.observe(&frame(1,"s",&"a".repeat(MAX_TOKEN+1)),"meeting");assert!(cache.token().is_none());
 }
}

#[cfg(test)]
mod acknowledgement_tests {
 use super::*;use serde_json::json;
 #[test]
 fn acknowledgement_requires_exact_cached_contents_and_is_removed_on_stop(){
  let mut cache=VoiceRecoveryCache::default();cache.begin(&json!({"session_id":"s"}));let id="0".repeat(32);let mut event=json!({"session_id":"s","logical_meeting_id":"m","event_seq":1,"status":"ready","token":"opaque","checkpoint_id":id});cache.observe(&event,"m");assert_eq!(cache.acknowledgement(&event,"m"),Some(id.as_str()));
  event["token"]=json!("different");assert!(cache.acknowledgement(&event,"m").is_none());event["token"]=json!("opaque");cache.clear();assert!(cache.acknowledgement(&event,"m").is_none());
 }
}
