import {readRecentSpeaker,type RecentSpeaker} from './recentSpeakers';
import {CaptionPart,readParts,samePartSources,belongsToCaption} from "./captionParts";
import {AnnotationState} from "./annotations";
import {t} from "./i18n";
export interface ServerEvent {
  prepared_agenda?:import("./MeetingPreparations").PreparationUse|null;
  type: string;
  session_id?: string;
  reference_context?:{enabled:boolean;terms:number;resources:number;glossary_revision:number;hash:string};
  context_glossary_unavailable?:boolean;
  event_seq?: number;
  source?: string;
  speaker_id?: number | null;
  speaker_status?: string;
  speaker_scope?: string;
  annotation_scope?: string;
  annotations?: AnnotationState;
  language?: string;
  target_language?: string;
  utterance_id?: string;
  source_revision?: number;
  translation_revision?: number;
  source_text?: string;
  translation_text?: string;
  translation?: string;
  text?: string;
  status?: string;
  start_sample?: number;
  end_sample?: number;
  [key: string]: unknown;
}
export interface Paragraph {
  transcriptionOnly?:boolean;
  parts?:CaptionPart[];
  parentCaptionKey?:string;
  endPosition?:number;
  id: string;
  session: string;
  source: string;
  speakerId?: number | null;
  speakerStatus?: string;
  speakerScope?: string;
  annotationScope?: string;
  captionKey?: string;
  speaking?: boolean;
  speechEnded?: boolean;
  language?: string;
  targetLanguage?: string;
  position: number;
  sourceText: string;
  translation: string;
  sourceRevision: number;
  translationRevision: number;
  translationFloor?: number;
  translatedSourceText?: string;
  translatedSourceRevision: number;
  sourceFinal: boolean;
  final: boolean;
  status: string;
  pending: boolean;
  interrupted: boolean;
}
export interface Notice {
  id: number;
  text: string;
  session: string | null;
  position: number;
}
export interface LiveSpeaker {
  streamId:string;version:number;observed:number;input:number;origin?:number;
  id:number|null;active:boolean;provisional:boolean;overlap:boolean;
  receivedAt?:number;receivedMonotonic?:number;
}
export interface Transcript {
  session: string | null;
  seq: number;
  captureSources?: string[];
  liveSpeakers?:Record<string,LiveSpeaker>;
  recentSpeakers?:Record<string,RecentSpeaker>;
  retiredSpeakerStreams?:Record<string,string[]>;
  speakerActivitySuspended?:boolean;
  paragraphs: Paragraph[];
  gaps: Notice[];
  sessionOrder: string[];
  annotations?: Record<string,AnnotationState>;
  annotationScope?: string;
  meetingId?: string;
  sessionMeetings?: Record<string,string>;
  retiredSessions?: string[];
  retiredCaptionKeys?:string[];
}
function notice(state: Transcript, text: string, position?: number): Notice {
  return {
    id: state.gaps.length + 1,
    text,
    session: state.session,
    position:
      position ??
      Math.max(
        -1,
        ...state.paragraphs
          .filter((p) => p.session === state.session)
          .map((p) => p.position),
        ...state.gaps
          .filter((g) => g.session === state.session)
          .map((g) => g.position),
      ) + 0.5,
  };
}
export function timeline(state: Transcript, visible?: ReadonlySet<Paragraph>) {
  const sessionRank = new Map<string, number>();
  state.sessionOrder.forEach((session, index) => {
    if (!sessionRank.has(session)) sessionRank.set(session, index);
  });
  return [
    ...state.paragraphs.filter(p => !visible || visible.has(p)).map((p) => ({
      kind: "paragraph" as const,
      paragraph: p,
      session: p.session,
      position: p.position,
    })),
    ...state.gaps.map((g) => ({
      kind: "notice" as const,
      notice: g,
      session: g.session,
      position: g.position,
    })),
  ].sort(
    (a, b) =>
      (sessionRank.get(a.session ?? "") ?? -1) -
        (sessionRank.get(b.session ?? "") ?? -1) ||
      a.position - b.position ||
      (a.kind !== b.kind
        ? a.kind === "notice"
          ? -1
          : 1
        : a.kind === "notice" && b.kind === "notice"
          ? a.notice.id - b.notice.id
          : a.kind === "paragraph" && b.kind === "paragraph"
            ? a.paragraph.source.localeCompare(b.paragraph.source) ||
              a.paragraph.id.localeCompare(b.paragraph.id)
            : 0),
  );
}
// Khmer commonly joins words without spaces. Use the platform's word
// segmentation when available; otherwise keep the conservative boundary.
type WordSegmenter = { segment(input:string): Iterable<{index:number}> };
const Segmenter = (Intl as unknown as {Segmenter?: new(locale:string, options:{granularity:'word'})=>WordSegmenter}).Segmenter;
const khmerSegmenter = Segmenter ? new Segmenter('km',{granularity:'word'}) : undefined;
function translationMatchesSource(source:string,basis:string,language?:string):boolean {
  const rawSource=source.normalize('NFC').toLowerCase().trim();
  const rawBasis=basis.normalize('NFC').toLowerCase().trim();
  // Preserve intra-token punctuation through whitespace normalization: a
  // contraction or decimal continues a word even if surrounding spacing changed.
  const normalize=(text:string)=>text
    .replace(/(\p{L})['’](?=\p{L})/gu,'$1\uE000')
    .replace(/(\p{N})[.,](?=\p{N})/gu,'$1\uE001')
    .replace(/[\p{P}\p{Z}\s]+/gu,' ').trim();
  const prefix=normalize(rawBasis),current=normalize(rawSource);
  if (!prefix || !current.startsWith(prefix)) return false;
  if (current.length===prefix.length) return true;
  const next=current.slice(prefix.length);
  if (/^[\uE000\uE001]/u.test(next)) return false;
  if (!/[\p{L}\p{M}\p{N}]$/u.test(prefix) || !/^[\p{L}\p{M}\p{N}]/u.test(next)) return true;
  if (language==='km' && khmerSegmenter && /[\u1780-\u17ff]$/u.test(prefix) && /^[\u1780-\u17ff]/u.test(next)) {
    return Array.from(khmerSegmenter.segment(current)).some(segment=>segment.index===prefix.length);
  }
  return false;
}
export const initialTranscript: Transcript = {
  session: null,
  seq: -1,
  paragraphs: [],
  gaps: [],
  sessionOrder: [],
};
export type Action =
  | { type: "event"; event: ServerEvent; receivedAt?:number; receivedMonotonic?:number }
  | { type: "gap"; text: string; interrupted?: boolean }
  | { type: "clear" }
  | { type: "retire_captions"; keys:string[] }
  | { type: "retire_sessions"; sessions:string[] }
  | { type: "capture"; sources: string[] }
  | { type: "annotations";scope:string;value:AnnotationState };
export function reducer(state: Transcript, action: Action): Transcript {
  if (action.type === "clear") return {
    ...initialTranscript,
    // Finishing the reader must not let queued results reopen the old meeting.
    retiredSessions:[...new Set([...(state.retiredSessions??[]),...state.sessionOrder,...(state.session?[state.session]:[])])],
  };
  if (action.type === "retire_sessions") {
    const retired=new Set(action.sessions);
    if(!state.sessionOrder.some(id=>retired.has(id)))return state;
    const keys=new Set(state.paragraphs.filter(p=>retired.has(p.session)).map(p=>p.captionKey).filter((key):key is string=>!!key));
    return {...state,...(retired.has(state.session??'')?{recentSpeakers:{},liveSpeakers:{},speakerActivitySuspended:true}:{}),retiredSessions:[...new Set([...(state.retiredSessions??[]),...action.sessions])],paragraphs:state.paragraphs.filter(p=>!retired.has(p.session)),gaps:state.gaps.filter(g=>!g.session||!retired.has(g.session)),sessionOrder:state.sessionOrder.filter(id=>!retired.has(id)),
      annotations:Object.fromEntries(Object.entries(state.annotations??{}).map(([scope,value])=>[scope,{...value,bookmarks:value.bookmarks.filter(key=>![...keys].some(p=>belongsToCaption(key,p))),overrides:Object.fromEntries(Object.entries(value.overrides).filter(([key])=>![...keys].some(p=>belongsToCaption(key,p))))}]))};
  }
  if(action.type==="retire_captions"){
    const keys=new Set(action.keys);
    return {...state,retiredCaptionKeys:[...new Set([...(state.retiredCaptionKeys??[]),...keys])],paragraphs:state.paragraphs.filter(p=>!p.captionKey||!keys.has(p.captionKey)),annotations:Object.fromEntries(Object.entries(state.annotations??{}).map(([scope,value])=>[scope,{...value,bookmarks:value.bookmarks.filter(k=>![...keys].some(p=>belongsToCaption(k,p))),overrides:Object.fromEntries(Object.entries(value.overrides).filter(([k])=>![...keys].some(p=>belongsToCaption(k,p))))}]))};
  }
  if (action.type === "capture") {
    const sources = [...new Set(action.sources)].sort();
    const paragraphs = state.paragraphs.map(p => p.speaking && !sources.includes(p.source) ? {...p, speaking: false} : p);
    if (sources.join('|') === state.captureSources?.join('|') && paragraphs.every((p, index) => p === state.paragraphs[index])) return state;
    return {...state, captureSources: sources, paragraphs,recentSpeakers:Object.fromEntries(Object.entries(state.recentSpeakers??{}).filter(([source])=>sources.includes(source))),liveSpeakers:Object.fromEntries(Object.entries(state.liveSpeakers??{}).map(([source,value])=>[source,sources.includes(source)?value:{...value,active:false}]))};
  }
  if (action.type === "annotations") {
    if ((state.annotations?.[action.scope]?.revision ?? -1) > action.value.revision) return state;
    return {...state,annotations:{...state.annotations,[action.scope]:action.value}};
  }
  if (action.type === "gap")
    return {
      ...state,
      gaps: [...state.gaps, notice(state, action.text)],
      ...(action.interrupted?{liveSpeakers:{},recentSpeakers:{},speakerActivitySuspended:true}:{}),
      paragraphs: action.interrupted
        ? state.paragraphs.map((p) =>
            p.final ? p : { ...p, speaking: false, pending: false, interrupted: true },
          )
        : state.paragraphs,
    };
  const e = action.event;
  if((e.type==="speaker.recent"||e.type==="speaker.activity")&&(!Number.isSafeInteger(e.event_seq)||(e.event_seq??0)<1))return state;
  if(e.session_id&&e.utterance_id&&state.retiredCaptionKeys?.includes(`${e.session_id}:${e.utterance_id}`))return state;
  if(e.session_id&&state.retiredSessions?.includes(e.session_id))return state;
  if (
    e.type === "session.ready" &&
    e.session_id &&
    state.sessionOrder.includes(e.session_id)
  )
    return state;
  if (
    e.type === "session.ready" &&
    e.session_id &&
    e.session_id !== state.session
  )
    return {
      ...state,
      session: e.session_id,
      liveSpeakers:{},recentSpeakers:{},retiredSpeakerStreams:{},speakerActivitySuspended:false,
      annotationScope: e.annotation_scope || e.session_id,
      meetingId: typeof e.meeting_id === "string" ? e.meeting_id : undefined,
      sessionMeetings: typeof e.meeting_id === "string" ? {...state.sessionMeetings,[e.session_id]:e.meeting_id} : state.sessionMeetings,
      annotations: e.annotations ? {...state.annotations,[e.annotation_scope || e.session_id]:e.annotations} : state.annotations,
      seq: e.event_seq ?? -1,
      sessionOrder: [...state.sessionOrder, e.session_id],
      paragraphs: state.paragraphs.map((p) =>
        p.final ? p : { ...p, speaking: false, pending: false, interrupted: true },
      ),
    };
  if (
    !state.session ||
    e.session_id !== state.session ||
    (e.event_seq ?? -1) <= state.seq
  )
    return state;
  const next = { ...state, seq: e.event_seq ?? state.seq };
  if (["session.paused", "session.finished"].includes(e.type)) return {...next,liveSpeakers:{},recentSpeakers:{},speakerActivitySuspended:true, paragraphs: state.paragraphs.map(p => p.speaking ? {...p, speaking: false} : p)};
  if (e.type === "session.resumed")return {...next,speakerActivitySuspended:false};
  if(e.type==="speaker.recent"){const recent=readRecentSpeaker(state,e,action.receivedAt,action.receivedMonotonic);return recent?{...next,recentSpeakers:{...state.recentSpeakers,[e.source!]:recent}}:next;}
  if (e.type === "speaker.activity") {
    const source=e.source,stream=e.stream_id,version=e.version,observed=e.observed_through_sample,input=e.input_through_sample,origin=e.origin_sample??0;
    if(typeof origin!=='number'||!Number.isSafeInteger(origin)||origin<0||typeof observed==='number'&&origin>observed||state.speakerActivitySuspended||!source||!['mic','system'].includes(source)||typeof stream!=='string'||!/^[A-Za-z0-9:_-]{1,128}$/.test(stream)||typeof version!=='number'||!Number.isSafeInteger(version)||version<1||typeof observed!=='number'||!Number.isSafeInteger(observed)||observed<0||typeof input!=='number'||!Number.isSafeInteger(input)||input<observed||typeof e.active!=='boolean'||typeof e.provisional!=='boolean'||typeof e.overlap!=='boolean')return next;
    const id=e.speaker_id==null?null:e.speaker_id;
    if(id!==null&&(typeof id!=='number'||!Number.isSafeInteger(id)||id<1||id>1000000))return next;
    const previous=state.liveSpeakers?.[source],retired=state.retiredSpeakerStreams?.[source]??[];
    if(retired.includes(stream)||previous&&(observed<previous.observed||input<previous.input||previous.streamId===stream&&version<=previous.version||previous.streamId!==stream&&input<=previous.input))return next;
    const recent={...state.recentSpeakers};
    if(previous&&previous.streamId!==stream||recent[source]&&(observed-recent[source].end>32000||e.active&&(e.overlap||id!==recent[source].id)&&observed>recent[source].end))delete recent[source];
    // A newer packet without new observed audio cannot renew a live indicator.
    const progress=!previous||observed>previous.observed;
    const receivedAt=progress?action.receivedAt:previous.receivedAt,receivedMonotonic=progress?action.receivedMonotonic:previous.receivedMonotonic;
    return {...next,recentSpeakers:recent,liveSpeakers:{...state.liveSpeakers,[source]:{streamId:stream,version,origin,observed,input,id,active:e.active&&(state.captureSources===undefined||state.captureSources.includes(source)),provisional:e.provisional,overlap:e.overlap,receivedAt,receivedMonotonic}},retiredSpeakerStreams:{...state.retiredSpeakerStreams,[source]:previous&&previous.streamId!==stream?[...retired,previous.streamId].slice(-16):retired}};
  }
  if (e.type === "speaker.tracking_gap" || e.type === "speaker.tracking_error") {
    const live={...state.liveSpeakers};
    for(const source of Object.keys(live))if(!e.source||e.source===source)live[source]={...live[source],active:false};
    const recent={...state.recentSpeakers};for(const source of Object.keys(recent))if(!e.source||e.source===source)delete recent[source];
    return {...next,recentSpeakers:recent,liveSpeakers:live,gaps:[...state.gaps,notice(state,e.type==='speaker.tracking_gap'?'화자 분석에 지연이 생겨 이 구간의 번호를 보류합니다.':'화자 분석을 중단했습니다. 자막은 계속 표시합니다.',e.start_sample)]};
  }
  if (e.type === "meeting.annotations" && e.annotations && e.annotation_scope) return reducer(next,{type:"annotations",scope:e.annotation_scope,value:e.annotations});
  if (e.type === "speech.activity_fallback") return {...next,gaps:[...state.gaps,notice(state,"음성 감지를 음량 기준으로 전환했습니다. 작은 목소리가 누락될 수 있습니다.",e.start_sample)]};
  if (e.type === "speaker.recovery_unavailable") return {...next,gaps:[...state.gaps,notice(state,"서버 재시작 대비 화자 복구 정보를 갱신하지 못했습니다.",0)]};
  if (e.type === "speaker.reset") return {...next,liveSpeakers:{},recentSpeakers:{}, gaps:[...state.gaps, notice(state, "화자 음성 기준이 초기화되어 번호를 이어서 부여합니다. 이전 화자와의 일치 여부는 다시 확인해 주세요.", 0)]};
  if (e.type === "audio.gap" && e.initial_alignment === true) return next;
  if (e.type === "audio.gap")
    return {
      ...next,
      recentSpeakers:e.source?Object.fromEntries(Object.entries(state.recentSpeakers??{}).filter(([source])=>source!==e.source)):{},
      gaps: [
        ...state.gaps,
        notice(
          state,
          e.initial_alignment
            ? "입력이 시작되었습니다."
            : "입력 오디오에 누락 구간이 있습니다.",
          e.start_sample,
        ),
      ],
    };
  if (!e.utterance_id) return next;
  const id = `${e.session_id}:${e.source}:${e.utterance_id}`;
  const index = state.paragraphs.findIndex((p) => p.id === id);
  const previous = index >= 0 ? state.paragraphs[index] : undefined;
  if (previous?.final || previous?.interrupted) return next;
  let p: Paragraph = previous
    ? { ...previous }
    : {
        id,
        session: e.session_id!,
        source: e.source ?? "mic",
        language: e.language,
        targetLanguage: e.target_language,
        position: e.start_sample ?? 0,
        sourceText: "",
        translation: "",
        sourceRevision: -1,
        translationRevision: -1,
        translatedSourceRevision: -1,
        sourceFinal: false,
        final: false,
        status: "",
        pending: false,
        interrupted: false,
      };
  p.captionKey = `${e.session_id}:${e.utterance_id}`;
  if(typeof e.transcription_only==='boolean')p.transcriptionOnly=e.transcription_only;
  p.annotationScope = e.annotation_scope || p.annotationScope;
  if (e.speaker_scope) p.speakerScope = e.speaker_scope;
  if (e.speaker_status) {
    p.speakerId = typeof e.speaker_id === "number" && Number.isInteger(e.speaker_id) && e.speaker_id > 0 ? e.speaker_id : null;
    p.speakerStatus = e.speaker_status;
  }
  if (e.type === "caption.started") p.speaking = !p.speechEnded && !p.sourceFinal && (state.captureSources === undefined || state.captureSources.includes(p.source));
  if (e.type === "caption.ended" || e.type === "source.final" || e.type === "caption.final") { p.speaking = false; p.speechEnded = true; }
  const sr = e.source_revision ?? 0,
    tr = e.translation_revision ?? 0;
  if (e.type === "caption.final") {
    const parts=readParts(e.parts,p.sourceFinal?p.sourceText:(e.text??e.source_text??p.sourceText),p.position,p.endPosition??e.end_sample??p.position);
    if (sr < p.sourceRevision || tr < p.translationRevision) return next;
    if(parts.length&&(!p.parts?.length||samePartSources(p.parts,parts)))p.parts=parts;
    p = {
      ...p,
      language: e.language || p.language,
      targetLanguage: e.target_language || p.targetLanguage,
      sourceText: p.sourceFinal
        ? p.sourceText
        : (e.text ?? e.source_text ?? p.sourceText),
      translation: e.translation ?? e.translation_text ?? p.translation,
      sourceRevision: sr,
      translationRevision: tr,
      translatedSourceRevision: sr,
      translatedSourceText: p.sourceFinal?p.sourceText:(e.text??e.source_text??p.sourceText),
      sourceFinal: true,
      final: true,
      pending: false,
      status: e.status ?? "ok",
    };
  } else if (e.type === "source.partial" || e.type === "source.final") {
    if (p.sourceFinal || sr <= p.sourceRevision) return next;
    p.language=e.language??p.language;
    p.targetLanguage=e.target_language??p.targetLanguage;
    p.sourceText = e.text ?? e.source_text ?? "";
    p.sourceRevision = sr;
    if(e.translation_reset===true || p.translation&&p.translatedSourceText&&!translationMatchesSource(p.sourceText,p.translatedSourceText,p.language)){
      p.translation="";p.translationFloor=sr;p.translatedSourceText=undefined;
    }
    p.sourceFinal = e.type === "source.final";
    p.endPosition=e.end_sample;
    if(p.sourceFinal)p.parts=readParts(e.parts,p.sourceText,p.position,e.end_sample??p.position);
    p.pending = p.translatedSourceRevision < sr;
  } else if (e.type === "translation.part_delta") {
    const i=e.part_index;
    if(!p.sourceFinal||!p.parts||typeof i!=="number"||!Number.isInteger(i)||i<0||i>=p.parts.length||sr!==p.sourceRevision||tr<p.translationRevision||typeof e.text!=="string"||e.text.length>16384)return next;
    const text=e.text;
    if(tr===p.translationRevision&&!text.startsWith(p.parts[i].translation))return next;
    p.parts=p.parts.map((part,index)=>({...part,translation:index===i?text:tr>p.translationRevision?"":part.translation}));
    p.translationRevision=tr;p.translatedSourceRevision=sr;p.pending=true;
  } else if (e.type.startsWith("translation.")) {
    if(sr<(p.translationFloor??-1))return next;
    if(p.parts?.length&&sr!==p.sourceRevision)return next;
    if (
      tr < p.translationRevision ||
      (tr === p.translationRevision &&
        sr < p.sourceRevision &&
        e.type === "translation.pending")
    )
      return next;
    if (
      e.type === "translation.cancelled" ||
      e.type === "translation.cancelling"
    )
      return next;
    if (tr > p.translationRevision) {
      if(p.parts?.length)p.parts=p.parts.map(part=>({...part,translation:"",status:"translation_pending"}));
      p.translationRevision = tr;
      // Keep the last readable draft while the replacement is being prepared.
      // Its first cumulative delta replaces it; older revisions remain rejected.
    }
    if (["translation.delta", "translation.partial"].includes(e.type)) {
      const basis=typeof e.translation_source_text==='string'?e.translation_source_text:undefined;
      if(basis&&!translationMatchesSource(p.sourceText,basis,p.language))return next;
      p.translation = e.text ?? "";
      p.translatedSourceText=basis??(sr===p.sourceRevision?p.sourceText:undefined);
    }
    p.translatedSourceRevision = sr;
    p.pending = e.type !== "translation.partial" || sr < p.sourceRevision;
  }
  const paragraphs = e.type === "caption.started" && p.speaking
    ? state.paragraphs.map(item => item.source === p.source && item.id !== p.id && item.speaking ? {...item, speaking: false} : item)
    : state.paragraphs.slice();
  // Insert after equal keys, preserving the previous stable-sort order.
  if (index < 0) {
    const rank = state.sessionOrder.indexOf(p.session);
    let lo = 0, hi = paragraphs.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      const item = paragraphs[mid];
      const cmp = state.sessionOrder.indexOf(item.session) - rank ||
        item.position - p.position || item.source.localeCompare(p.source);
      if (cmp <= 0) lo = mid + 1;
      else hi = mid;
    }
    paragraphs.splice(lo, 0, p);
  } else paragraphs[index] = p;
  return { ...next, paragraphs };
}
export function sourceStatus(status: string, enabled: boolean) {
  if (!enabled) return t("꺼짐");
  if (status.startsWith("permission.denied"))
    return t("권한 필요 · 시스템 설정에서 허용");
  if (status.startsWith("permission.pending")) return t("권한 확인 중");
  if (status.startsWith("capture.started")) return t("입력 중");
  if (status.startsWith("device.changed")) return t("장치 변경 · 다시 연결 중");
  if (status.startsWith("error")) return t("입력 오류 · 장치와 권한 확인");
  if (status.startsWith("audio.gap")) return t("일부 입력 누락");
  return t(status);
}
export const errors: Record<string, string> = {
  no_speech: "음성이 감지되지 않았습니다",
  empty_asr: "인식된 음성이 없습니다",
  empty_translation: "번역 결과가 비어 있습니다",
  truncated: "번역 길이 제한에 도달했습니다",
  asr_error: "음성 인식 오류",
  translation_error: "번역 오류",
  overloaded: "서버 처리 용량 초과",
  deadline_exceeded: "처리 제한 시간 초과",
};
