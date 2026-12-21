import { describe, it, expect } from "vitest";
import {
  reducer,
  initialTranscript,
  ServerEvent,
  Transcript,
  sourceStatus,
  timeline,
} from "./transcript";
const event = (
  s: Transcript,
  type: string,
  fields: Partial<ServerEvent> = {},
) =>
  reducer(s, {
    type: "event",
    event: {
      type,
      session_id: "a",
      event_seq: s.seq + 1,
      source: "mic",
      utterance_id: "u1",
      source_revision: 1,
      translation_revision: 1,
      start_sample: 0,
      ...fields,
    },
  });
function ready() {
  return event(initialTranscript, "session.ready");
}
it('updates detected language before final and preserves transcription-only mode',()=>{
 let state=event(ready(),'caption.started',{language:'en',target_language:'ko'});
 state=event(state,'source.partial',{language:'ko',target_language:'ru',text:'원문',transcription_only:true});
 expect(state.paragraphs[0]).toMatchObject({language:'ko',targetLanguage:'ru',transcriptionOnly:true});
 state=event(state,'source.final',{source_revision:2,language:'ko',target_language:'ru',text:'확정'});
 expect(event(state,'source.partial',{source_revision:1,language:'en',text:'old'}).paragraphs[0].language).toBe('ko');
});
describe("versioned caption snapshots", () => {
  it("replaces cumulative translation rather than appending and drops stale revisions", () => {
    let s = event(ready(), "source.partial", { text: "hello" });
    s = event(s, "translation.delta", { text: "안" });
    s = event(s, "translation.delta", { text: "안녕" });
    expect(s.paragraphs[0].translation).toBe("안녕");
    s = event(s, "translation.pending", { translation_revision: 2 });
    s = event(s, "translation.delta", {
      text: "stale",
      translation_revision: 1,
    });
    expect(s.paragraphs[0].translation).toBe("안녕");
    expect(s.paragraphs[0].pending).toBe(true);
    s = event(s, "translation.started", { translation_revision: 2, text: "" });
    expect(s.paragraphs[0].translation).toBe("안녕");
    s = event(s, "translation.delta", {
      text: "안녕하세요",
      translation_revision: 2,
    });
    expect(s.paragraphs[0].translation).toBe("안녕하세요");
  });
  it("never mutates finalized source or paragraph, uses real server final fields", () => {
    let s = event(ready(), "source.final", { text: "fixed" });
    s = event(s, "source.partial", { text: "changed", source_revision: 2 });
    expect(s.paragraphs[0].sourceText).toBe("fixed");
    s = event(s, "caption.final", {
      text: "fixed",
      translation: "완료",
      status: "ok",
    });
    const p = s.paragraphs[0];
    s = event(s, "translation.delta", {
      text: "changed",
      translation_revision: 5,
    });
    expect(s.paragraphs[0]).toEqual(p);
  });
  it("isolates sockets and preserves finals while interrupting pending work", () => {
    let s = event(ready(), "caption.final", {
      text: "one",
      translation: "하나",
      status: "ok",
    });
    s = event(s, "source.partial", { utterance_id: "u2", text: "pending" });
    s = event(s, "session.ready", { session_id: "b", event_seq: 0 });
    expect(s.paragraphs[0].final).toBe(true);
    expect(s.paragraphs[1].interrupted).toBe(true);
    const before = s;
    expect(event(s, "session.ready", { session_id: "a", event_seq: 501 })).toBe(
      before,
    );
    s = event(s, "caption.final", {
      text: "old",
      session_id: "a",
      event_seq: 500,
    });
    expect(s).toBe(before);
  });
  it("distinguishes pending translation, final failure and audio gaps", () => {
    let s = event(ready(), "translation.pending");
    expect(s.paragraphs[0].pending).toBe(true);
    s = reducer(s, { type: "gap", text: "audio discontinuity" });
    expect(s.paragraphs[0].interrupted).toBe(false);
    s = event(s, "caption.final", {
      text: "original",
      translation: "",
      status: "translation_error",
    });
    expect(s.paragraphs[0]).toMatchObject({
      final: true,
      pending: false,
      status: "translation_error",
      sourceText: "original",
    });
  });
  it("rejects old event sequence and orders by capture position", () => {
    let s = event(ready(), "source.partial", {
      start_sample: 100,
      text: "later",
    });
    s = event(s, "source.partial", {
      utterance_id: "u2",
      source: "system",
      start_sample: 0,
      text: "earlier",
    });
    expect(s.paragraphs.map((p) => p.sourceText)).toEqual(["earlier", "later"]);
    expect(event(s, "source.partial", { event_seq: 0, text: "bad" })).toBe(s);
  });
  it("marks an older completed translation as updating after a newer source snapshot", () => {
    let s = event(ready(), "source.partial", { text: "old" });
    s = event(s, "translation.partial", { text: "이전" });
    expect(s.paragraphs[0].pending).toBe(false);
    s = event(s, "source.partial", { text: "new", source_revision: 2 });
    expect(s.paragraphs[0].pending).toBe(true);
    s = event(s, "translation.partial", { text: "이전", source_revision: 1 });
    expect(s.paragraphs[0].pending).toBe(true);
  });
  it("keeps an interruption notice between its old session and new session captions", () => {
    let s = event(ready(), "caption.final", {
      text: "old",
      translation: "이전",
      status: "ok",
    });
    s = reducer(s, { type: "gap", text: "connection lost", interrupted: true });
    s = event(s, "session.ready", { session_id: "b", event_seq: 0 });
    s = event(s, "source.partial", {
      session_id: "b",
      utterance_id: "new",
      text: "new",
      start_sample: 0,
    });
    expect(
      timeline(s).map((item) =>
        item.kind === "notice" ? item.notice.text : item.paragraph.sourceText,
      ),
    ).toEqual(["old", "connection lost", "new"]);
  });
  it("suppresses initial alignment while retaining real missing audio", () => {
    let s = event(ready(), "audio.gap", {
      initial_alignment: true,
      start_sample: 0,
    });
    s = event(s, "audio.gap", { start_sample: 1600 });
    expect(s.gaps.map((g) => g.text)).toEqual([
      "입력 오디오에 누락 구간이 있습니다.",
    ]);
  });
  it("keeps one source permission failure distinct from the usable other source", () => {
    expect(sourceStatus("permission.denied:microphone", true)).toContain(
      "권한",
    );
    expect(sourceStatus("capture.started:system_audio", true)).toBe("입력 중");
    expect(sourceStatus("capture.started:microphone", false)).toBe("꺼짐");
  });
});

describe("speaker identity", () => {
  it("keeps returning speaker numbers, ends the active indicator and ignores stale identities", () => {
    let s = ready();
    s = event(s, "caption.started", {speaker_id: null, speaker_status: "pending", speaker_scope: "meeting"});
    s = event(s, "source.partial", {text: "hello", speaker_id: 2, speaker_status: "matched", speaker_scope: "meeting"});
    expect(s.paragraphs[0].speakerId).toBe(2);
    expect(s.paragraphs[0].speaking).toBe(true);
    s = event(s, "caption.ended", {speaker_id: 2, speaker_status: "matched"});
    expect(s.paragraphs[0].speaking).toBe(false);
    s = event(s, "caption.final", {text:"hello",translation:"안녕",speaker_id:2,speaker_status:"matched"});
    const final = s.paragraphs[0];
    s = event(s, "source.partial", {speaker_id:7,speaker_status:"new",source_revision:99});
    expect(s.paragraphs[0]).toEqual(final);
    s = event(s, "caption.started", {utterance_id:"u2",speaker_id:2,speaker_status:"matched",speaker_scope:"meeting"});
    expect(s.paragraphs[1].speakerId).toBe(2);
    expect(s.paragraphs[1].speakerScope).toBe("meeting");
  });
  it("withdraws a single-person estimate when the final voice analysis finds a mixed turn", () => {
    let s=event(ready(),"source.partial",{text:"one two",speaker_id:1,speaker_status:"new"});
    s=event(s,"source.final",{text:"one two",source_revision:2,speaker_id:null,speaker_status:"mixed"});
    expect(s.paragraphs[0].speakerId).toBeNull();
    expect(s.paragraphs[0].speakerStatus).toBe("mixed");
  });
});

it("keeps user annotations separate from immutable finals and rejects older metadata revisions",()=>{
 let s=event(initialTranscript,"session.ready",{annotation_scope:"m",meeting_id:"m"});
 s=event(s,"caption.final",{text:"original",translation:"번역",speaker_id:1,speaker_status:"matched",annotation_scope:"m"});
 const raw=s.paragraphs[0];
 const metadata={revision:2,aliases:{"1":"민수"},merges:{},overrides:{},bookmarks:[],raw_notes:"memo",can_undo:true,last_change:"화자 이름"};
 s=reducer(s,{type:"annotations",scope:"m",value:metadata});expect(s.paragraphs[0]).toEqual(raw);
 s=reducer(s,{type:"annotations",scope:"m",value:{...metadata,revision:1,raw_notes:"stale"}});expect(s.annotations?.m.raw_notes).toBe("memo");
});

it("keeps an unsaved meeting's people and annotations in the same scope across transport sessions",()=>{
 const scope="memory:meeting:voice-scope",metadata={revision:2,aliases:{"1":"연구자"},merges:{},overrides:{},bookmarks:["a:u1"],raw_notes:"연결 전 메모",can_undo:true,last_change:"개인 메모"};
 let s=event(initialTranscript,"session.ready",{annotation_scope:scope,annotations:metadata});
 s=event(s,"caption.final",{text:"before reconnect",translation:"연결 전",speaker_id:1,speaker_status:"matched",annotation_scope:scope});
 s=event(s,"session.ready",{session_id:"b",annotation_scope:scope,annotations:metadata,speaker_continuity:"resumed"});
 s=event(s,"caption.final",{session_id:"b",text:"returned speaker",translation:"다시 발언",speaker_id:1,speaker_status:"matched",annotation_scope:scope});
 expect(s.meetingId).toBeUndefined();expect(s.paragraphs.map(p=>p.annotationScope)).toEqual([scope,scope]);expect(s.paragraphs.map(p=>p.speakerId)).toEqual([1,1]);expect(s.annotations?.[scope]).toEqual(metadata);expect(s.paragraphs.map(p=>p.captionKey)).toEqual(["a:u1","b:u1"]);
});

describe("active speech lifecycle",()=>{
 it("clears the speaking indicator on an interrupted connection without changing the captured source",()=>{
  let s=event(ready(),"caption.started");s=event(s,"source.partial",{text:"already spoken",speaker_id:1,speaker_status:"new"});
  s=reducer(s,{type:"gap",text:"connection lost",interrupted:true});
  expect(s.paragraphs[0].speaking).toBe(false);
  expect(s.paragraphs[0].sourceText).toBe("already spoken");
  expect(s.paragraphs[0].interrupted).toBe(true);
 });
 it("replaces the active turn on the same input while allowing a second input to overlap",()=>{
  let s=event(ready(),"caption.started",{utterance_id:"a"});
  s=event(s,"caption.started",{utterance_id:"b",source:"system"});
  s=event(s,"caption.started",{utterance_id:"c"});
  expect(s.paragraphs.filter(p=>p.speaking).map(p=>p.id).sort()).toEqual(["a:mic:c","a:system:b"]);
 });
 it("ends speaking on a server pause while keeping pending translation available",()=>{
  let s=event(ready(),"caption.started");s=event(s,"source.partial",{text:"draft"});
  s=event(s,"session.paused",{utterance_id:undefined});
  expect(s.paragraphs[0].speaking).toBe(false);
  expect(s.paragraphs[0].pending).toBe(true);
  expect(s.paragraphs[0].interrupted).toBe(false);
 });
});

it("mutes input activity immediately, ignores buffered starts while muted, and never revives them from late recognition",()=>{
 let s=reducer(ready(),{type:"capture",sources:["mic","system"]});
 s=event(s,"caption.started");s=event(s,"source.partial",{text:"keep this"});
 s=reducer(s,{type:"capture",sources:["system"]});
 expect(s.paragraphs[0].speaking).toBe(false);
 s=event(s,"caption.started",{utterance_id:"muted"});
 expect(s.paragraphs.some(p=>p.speaking)).toBe(false);
 s=reducer(s,{type:"capture",sources:["mic","system"]});
 s=event(s,"source.partial",{utterance_id:"muted",text:"buffered",speaker_id:2,speaker_status:"matched"});
 expect(s.paragraphs.some(p=>p.speaking)).toBe(false);
 s=event(s,"caption.started",{utterance_id:"fresh"});
 expect(s.paragraphs.filter(p=>p.speaking).map(p=>p.captionKey)).toEqual(["a:fresh"]);
 expect(reducer(s,{type:"capture",sources:["system","mic"]})).toBe(s);
});
it("keeps an ended turn inactive through late identities, final translations, duplicate starts and reconnect",()=>{
 let s=event(ready(),"caption.started");s=event(s,"caption.ended");
 s=event(s,"speaker.updated",{speaker_id:1,speaker_status:"new"});
 s=event(s,"caption.started");expect(s.paragraphs[0].speaking).toBe(false);
 s=event(s,"source.final",{text:"closed source"});
 s=event(s,"caption.started",{utterance_id:"next"});
 s=event(s,"caption.final",{text:"closed source",translation:"확정 번역",speaker_id:1,speaker_status:"matched"});
 expect(s.paragraphs.filter(p=>p.speaking).map(p=>p.captionKey)).toEqual(["a:next"]);
 s=event(s,"session.ready",{session_id:"b",event_seq:0,utterance_id:undefined});
 expect(s.paragraphs.some(p=>p.speaking)).toBe(false);
 expect(s.paragraphs.find(p=>p.captionKey==="a:u1")?.translation).toBe("확정 번역");
});

it("keeps speech-detector fallback separate from lost audio and ignores a stale connection",()=>{
 let s=event(ready(),"speech.activity_fallback",{start_sample:16000});
 expect(s.gaps.at(-1)?.text).toContain("작은 목소리가 누락될 수 있습니다");
 expect(s.gaps.at(-1)?.text).not.toContain("누락 구간");
 const before=s;s=event(s,"speech.activity_fallback",{session_id:"old"});expect(s).toBe(before);
});

it("retires saved sessions without erasing memo or accepting a late old event",()=>{
 let state=event(initialTranscript,"session.ready",{meeting_id:"saved"});
 state=event(state,"source.final",{text:"PRIVATE OLD",speaker_id:7});
 state={...state,annotations:{saved:{revision:1,aliases:{"7":"KEEP NAME"},merges:{},overrides:{"a:u1":7},bookmarks:["a:u1"],raw_notes:"KEEP MEMO",can_undo:true,last_change:""}}};
 expect(state.sessionMeetings).toEqual({a:"saved"});
 state=reducer(state,{type:"retire_sessions",sessions:["a"]});
 expect(state.paragraphs).toEqual([]);expect(state.annotations?.saved.raw_notes).toBe("KEEP MEMO");expect(state.annotations?.saved.aliases).toEqual({"7":"KEEP NAME"});expect(state.annotations?.saved.bookmarks).toEqual([]);
 expect(event(state,"source.final",{text:"LATE OLD",event_seq:999})).toBe(state);
 expect(event(state,"session.ready",{event_seq:1000})).toBe(state);
 state=event(state,"session.ready",{session_id:"b",meeting_id:"saved",event_seq:0});
 state=event(state,"source.final",{session_id:"b",text:"NEW SPEECH",event_seq:1});
 expect(state.paragraphs.map(p=>p.sourceText)).toEqual(["NEW SPEECH"]);
});
it('removes selected stored captions and ignores their late events while keeping other speech',()=>{
 let value=initialTranscript;value=reducer(value,{type:'event',event:{type:'session.ready',session_id:'s',event_seq:0,meeting_id:'saved'}});
 for(const [i,id] of ['one','two'].entries())value=reducer(value,{type:'event',event:{type:'caption.final',session_id:'s',event_seq:i+1,utterance_id:id,source:'mic',source_revision:1,translation_revision:1,text:id,translation:id,status:'ok'}});
 value=reducer(value,{type:'retire_captions',keys:['s:one']});expect(value.paragraphs.map(p=>p.captionKey)).toEqual(['s:two']);
 const after=reducer(value,{type:'event',event:{type:'source.final',session_id:'s',event_seq:99,utterance_id:'one',source:'mic',text:'DELETED'}});expect(after).toBe(value);
});

it('clears a rejected short-speech hypothesis and cannot resurrect its obsolete translation',()=>{
 let s=event(ready(),'source.partial',{text:'you'});
 s=event(s,'translation.delta',{text:'당신'});
 s=event(s,'source.final',{text:'',source_revision:2});
 s=event(s,'caption.final',{text:'',translation:'',source_revision:2,translation_revision:2,status:'no_speech'});
 expect(s.paragraphs[0]).toMatchObject({sourceText:'',translation:'',final:true,status:'no_speech'});
 s=event(s,'translation.delta',{text:'당신',source_revision:1,translation_revision:1});
 expect(s.paragraphs[0]).toMatchObject({sourceText:'',translation:'',final:true,status:'no_speech'});
 // Independent genuine repeats retain their distinct identities and wording.
 s=event(s,'caption.final',{utterance_id:'real1',text:'you',translation:'당신',source_revision:1,translation_revision:1,status:'ok'});
 s=event(s,'caption.final',{utterance_id:'real2',text:'you',translation:'당신',source_revision:1,translation_revision:1,status:'ok'});
 expect(s.paragraphs.filter(p=>p.sourceText==='you')).toHaveLength(2);
});

it('keeps a queued translation timeout final and ignores a late translation',()=>{
 let s=event(ready(),'source.final',{text:'Please confirm the schedule.',source_revision:3,translation_revision:1});
 s=event(s,'translation.pending',{source_revision:3,translation_revision:2,is_final_source:true});
 s=event(s,'caption.final',{text:'Please confirm the schedule.',translation:'',source_revision:3,translation_revision:2,status:'deadline_exceeded'});
 expect(s.paragraphs[0]).toMatchObject({sourceText:'Please confirm the schedule.',translation:'',final:true,pending:false,status:'deadline_exceeded'});
 s=event(s,'translation.delta',{text:'늦은 번역',source_revision:3,translation_revision:2});
 expect(s.paragraphs[0]).toMatchObject({sourceText:'Please confirm the schedule.',translation:'',final:true,pending:false,status:'deadline_exceeded'});
});

it('clears the old full-utterance translation when a stable clause is split and rejects its late deltas',()=>{
 let state=event(ready(),'source.partial',{text:'First clause. Second clause.',source_revision:1});
 state=event(state,'translation.delta',{text:'첫 구절. 두 번째 구절.',source_revision:1,translation_revision:1});
 state=event(state,'source.partial',{text:'First clause.',source_revision:2,translation_reset:true});
 expect(state.paragraphs[0].translation).toBe('');
 state=event(state,'translation.delta',{text:'이전 전체 번역',source_revision:1,translation_revision:1});
 expect(state.paragraphs[0].translation).toBe('');
 state=event(state,'source.final',{text:'First clause.',source_revision:3});
 state=event(state,'caption.final',{text:'First clause.',translation:'첫 구절.',source_revision:3,translation_revision:2,status:'ok'});
 state=event(state,'translation.delta',{text:'뒤늦은 번역',source_revision:1,translation_revision:1});
 expect(state.paragraphs[0]).toMatchObject({sourceText:'First clause.',translation:'첫 구절.',final:true});
});

it('clears the reader on finish while rejecting retired sessions across repeated meetings',()=>{
 let state=event(ready(),'caption.final',{text:'Old',translation:'이전',status:'ok'});
 state=reducer(state,{type:'clear'});
 expect(state.session).toBeNull();expect(state.paragraphs).toEqual([]);expect(state.annotationScope).toBeUndefined();
 expect(event(state,'session.ready')).toBe(state);expect(event(state,'caption.final',{event_seq:999,text:'Late'})).toBe(state);
 state=event(state,'session.ready',{session_id:'b',event_seq:0});
 state=event(state,'source.partial',{session_id:'b',event_seq:1,text:'Next'});expect(state.paragraphs[0].sourceText).toBe('Next');
 state=reducer(state,{type:'clear'});expect(state.retiredSessions).toEqual(['a','b']);
 expect(event(state,'session.ready',{session_id:'a'})).toBe(state);expect(event(state,'session.ready',{session_id:'b'})).toBe(state);
});

it('removes a draft translation when its source was corrected, and rejects late deltas of that wording',()=>{
 let s=event(ready(),'source.partial',{text:'You are moving tomorrow.',source_revision:1});
 s=event(s,'translation.delta',{text:'당신은 내일 이사합니다.',translation_source_text:'You are moving tomorrow.',source_revision:1,translation_revision:1});
 expect(s.paragraphs[0].translation).toBe('당신은 내일 이사합니다.');
 s=event(s,'source.partial',{text:'We are meeting tomorrow.',source_revision:2});
 expect(s.paragraphs[0].translation).toBe('');
 s=event(s,'translation.delta',{text:'당신은 내일 이사합니다. (이전)',translation_source_text:'You are moving tomorrow.',source_revision:1,translation_revision:1});
 expect(s.paragraphs[0].translation).toBe('');
 s=event(s,'translation.delta',{text:'우리는 내일 만납니다.',translation_source_text:'We are meeting tomorrow.',source_revision:2,translation_revision:2});
 expect(s.paragraphs[0].translation).toBe('우리는 내일 만납니다.');
});
it('clears a longer quantity and ignores its late translation when the source shrinks',()=>{
 let s=event(ready(),'source.partial',{text:'We ordered 30',source_revision:1});
 s=event(s,'translation.delta',{text:'30개를 주문했습니다.',translation_source_text:'We ordered 30',source_revision:1,translation_revision:1});
 s=event(s,'source.partial',{text:'We ordered 3',source_revision:2});
 expect(s.paragraphs[0].translation).toBe('');
 s=event(s,'translation.delta',{text:'30개를 주문했습니다.',translation_source_text:'We ordered 30',source_revision:1,translation_revision:1});
 expect(s.paragraphs[0].translation).toBe('');
 s=event(s,'translation.delta',{text:'3개를 주문했습니다.',translation_source_text:'We ordered 3',source_revision:3,translation_revision:2});
 expect(s.paragraphs[0].translation).toBe('3개를 주문했습니다.');
});
it('retains a translation of an unchanged agreed prefix as the source grows',()=>{
 let s=event(ready(),'source.partial',{text:'We meet tomorrow at noon.',source_revision:1});
 s=event(s,'translation.delta',{text:'우리는 내일 만납니다.',translation_source_text:'We meet tomorrow',source_revision:1,translation_revision:1});
 s=event(s,'source.partial',{text:'We meet tomorrow at the office.',source_revision:2});
 expect(s.paragraphs[0].translation).toBe('우리는 내일 만납니다.');
 s=event(s,'source.partial',{text:'We meet on Friday.',source_revision:3});
 expect(s.paragraphs[0].translation).toBe('');
});

it('does not pair a translation of a different whole word with a longer word that only shares letters',()=>{
 let s=event(ready(),'source.partial',{text:'The caterpillar moved.',source_revision:1});
 s=event(s,'translation.delta',{text:'그 고양이',translation_source_text:'The cat',source_revision:1,translation_revision:1});
 expect(s.paragraphs[0].translation).toBe('');
});

it('clears translations when a word or a decimal continues',()=>{
 for(const [basis,source] of [['안','안돼요'],['좋아','좋아요'],['cat','caterpillar'],['при','привет'],['xin','xinh'],['আমি','আমির'],['សួស','សួស្តី'],['3','3.5'],['3','3,5'],['I can',"I can't"],['I can','I can’t'],['I can.','I can’t'],['I can',"I  can't"],['I, can','I can’t'],['The 3','The  3.5'],['I won',"I won't"]]){
  let s=event(ready(),'source.partial',{text:basis,source_revision:1});
  s=event(s,'translation.delta',{text:'이전 번역',translation_source_text:basis,source_revision:1,translation_revision:1});
  expect(s.paragraphs[0].translation).toBe('이전 번역');
  s=event(s,'source.partial',{text:source,source_revision:2});
  expect(s.paragraphs[0].translation).toBe('');
  s=event(s,'translation.delta',{text:'늦은 이전 번역',translation_source_text:basis,source_revision:1,translation_revision:1});
  expect(s.paragraphs[0].translation).toBe('');
 }
});

it('retains a Khmer translation when a following word starts without a space',()=>{
 let s=event(ready(),'source.partial',{language:'km',text:'សំណើម នៅលើដៃរបស់អ្នក',source_revision:1});
 s=event(s,'translation.delta',{text:'Moisture on your hands',translation_source_text:'សំណើម នៅលើដៃរបស់អ្នក',source_revision:1,translation_revision:1});
 s=event(s,'source.partial',{language:'km',text:'សំណើម នៅលើដៃរបស់អ្នកនឹងមានប្រតិកម្ម',source_revision:2});
 expect(s.paragraphs[0].translation).toBe('Moisture on your hands');
});

describe('filtered timeline ownership',()=>{
 it('keeps interruption notices and only the selected session owner when caption IDs repeat',()=>{
  let state=event(ready(),'caption.final',{text:'old',translation:'이전',status:'ok'});
  state=reducer(state,{type:'gap',text:'connection lost',interrupted:true});
  state=event(state,'session.ready',{session_id:'b',event_seq:0});
  state=event(state,'caption.final',{session_id:'b',text:'new',translation:'새 자막',status:'ok'});
  const selected=state.paragraphs.find(p=>p.session==='b')!;
  const actual=timeline(state,new Set([selected]));
  expect(actual.map(i=>i.kind==='notice'?i.notice.text:i.paragraph.sourceText)).toEqual(['connection lost','new']);
  expect(actual.filter(i=>i.kind==='paragraph').map(i=>i.paragraph)).toEqual([selected]);
  expect(timeline(state,new Set()).every(i=>i.kind==='notice')).toBe(true);
 });
 it('preserves the existing order for filters, unknown sessions and duplicate order entries',()=>{
  let state=event(ready(),'source.partial',{text:'one',start_sample:1600});
  state=event(state,'source.partial',{utterance_id:'u2',text:'two',start_sample:0});
  state=reducer(state,{type:'gap',text:'gap'});
  state={...state,sessionOrder:['a','b','a']};
  const detached={...state.paragraphs[0],session:'unknown',id:'detached'};
  state={...state,paragraphs:[...state.paragraphs,detached]};
  for(const visible of [state.paragraphs,state.paragraphs.slice(1),[]]){
   const old=timeline(state).filter(i=>i.kind==='notice'||visible.includes(i.paragraph));
   expect(timeline(state,new Set(visible))).toEqual(old);
  }
 });
});
