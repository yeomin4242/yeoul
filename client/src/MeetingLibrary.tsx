import {ArchiveReader,appendSection,type Section,type PageAt} from "./archiveReader";
import {ApiRequestError} from "./api";
import type {ApiRequest} from "./api.generated";
import {OfflineRecovery} from './OfflineRecovery';
import {alignedScreen,playingCaption,PlaybackSelection} from './meetingTimeline';
import {MeetingReview} from './MeetingReview';
import {ownsDialogFocus,registerFocusModal,dialogTabStops} from "./accessibility";
import {MeetingAudio} from './MeetingAudio';
import {NotesRevision} from "./NotesRevision";
import {TranscriptRetention} from "./TranscriptRetention";
import {useArchiveLease} from "./ArchiveLease";
import {CalendarMeetings} from "./CalendarMeetings";
import {PersonalContextSnapshot} from "./PersonalContext";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import {ArchiveBackup} from "./ArchiveBackup";
import {Select} from "./ui/Select";
import {CollectionQuestions} from "./CollectionQuestions";
import {MeetingPreparations,Preparation,PreparationAgenda} from "./MeetingPreparations";
import {ContextSnapshot} from "./MeetingContext";
import {GlossaryManager} from "./GlossaryManager";
import {AutoNotesPanel} from "./AutoNotes";
import {MeetingExport} from "./MeetingExport";
import {MeetingQuestions,QuestionSource,forgetQuestionDrafts} from "./MeetingQuestions";
import {NoteTemplates} from "./NoteTemplates";
import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { invoke } from "./api";
import {AnnotationState,emptyAnnotations,useAnnotationActions} from "./annotations";
import {MeetingTools} from "./MeetingTools";
import { captionTime } from "./speakers";
import { languages as languageLabels, type Lang } from "./languages";
import {ArchiveFields,LibraryFilters,Catalog,SearchMatch,MeetingMetadata,NotesHistory,emptyCatalog,archiveRequest} from "./ArchiveControls";
import {LibraryWindowButton} from "./LibraryWindowButton";
import { NotesDocument } from "./NotesDocument";
import { WifiOff, NotebookPen, SlidersHorizontal, LoaderCircle, CalendarDays, ArrowLeft, BookOpen, Check, ChevronDown, Copy, Languages, Pencil, Printer, RefreshCw, Trash2, X, MoreHorizontal, MessageCircle } from "lucide-react";
import {
  Caption,
  captionParts,
  compactDate,
  failure,
  formatDate as date,
  LibraryRequest as Request,
  MeetingDetail,
  meetingDuration,
  MeetingSnapshot,
  MeetingSummary,
  mergeMeetingDetail,
  rawRequest,
  statusLabel,
} from "./components/library/types";
import { SnapshotGallery, TimelineScreen } from "./components/library/SnapshotGallery";
import { MeetingListPane } from "./components/library/MeetingListPane";
import { MeetingTranscriptSection } from "./components/library/MeetingTranscriptSection";
import { t as translate, useT } from "./i18n";

export type { MeetingDetail, MeetingSnapshot, MeetingSummary };
export { mergeMeetingDetail };
export function MeetingLibrary({ onClose, active, initialMeetingId, onAnnotationsChanged,onApplyPreparation,returnFocus,calendarRequest=0 }: {calendarRequest?:number;returnFocus?:HTMLElement|null;onApplyPreparation?:(value:Preparation)=>void; onAnnotationsChanged?:(scope:string,value:AnnotationState)=>void; onClose: () => void; active: boolean; initialMeetingId?: string }) {
  const { t, locale } = useT();
  const reader=useRef<ArchiveReader|null>(null);
  if(!reader.current)reader.current=new ArchiveReader(<T,>(value:ApiRequest)=>invoke<T>("library_request",{request:value}));
  const request=<T,>(value:Request):Promise<T>=>value.op==="get"?reader.current!.meeting(value.meeting_id!)as Promise<T>:rawRequest<T>(value);
  const listEpoch=useRef(0);
  const pageInFlight=useRef(0),pageTask=useRef(0),timelineRequested=useRef("");
  const [listPage,setListPage]=useState<{cursor:string|null;version:string;total:number}>({cursor:null,version:"",total:0});
  const [listMoreBusy,setListMoreBusy]=useState(false),[listMoreError,setListMoreError]=useState("");
  const [sectionBusy,setSectionBusy]=useState<Section|null>(null),[sectionError,setSectionError]=useState("");
  const collectionReturn=useRef<HTMLElement|null>(null);
  const preparationReturn=useRef<HTMLElement|null>(null),preparationReferenceKey=useRef("");
  const [preparationsOpen,setPreparationsOpen]=useState(false),[unsafePreparation,setUnsafePreparation]=useState(false);
  const [calendarOpen,setCalendarOpen]=useState(calendarRequest>0),[calendarPreparation,setCalendarPreparation]=useState<{id:string;sequence:number;notice?:string}>();
  const [glossaryOpen,setGlossaryOpen]=useState(false);
  const [query, setQuery] = useState("");
  const [filters,setFilters]=useState<LibraryFilters>({});
  const [catalog,setCatalog]=useState<Catalog>(emptyCatalog);
  const [metadataDirty,setMetadataDirty]=useState(false);
  const [autoRefresh,setAutoRefresh]=useState(0);
  const autoRefreshPending=useRef(false);
  const [backupBusy,setBackupBusy]=useState(false),[backupEpoch,setBackupEpoch]=useState(0);
  const importFocus=useRef(false);
  const [utilitiesOpen,setUtilitiesOpen]=useState(false),[questionSelectionOpen,setQuestionSelectionOpen]=useState(false);
  const [questionBusy,setQuestionBusy]=useState(false),[revisionBusy,setRevisionBusy]=useState(false);
  const [retentionBusy,setRetentionBusy]=useState(false);
  const interactionBusy=questionBusy||revisionBusy||backupBusy||retentionBusy;
  const [sourceEpoch,setSourceEpoch]=useState(0),[sourceNotice,setSourceNotice]=useState("");
  const [questionScope,setQuestionScope]=useState<{id:string;title:string}[]>([]);
  const [collectionNotice,setCollectionNotice]=useState("");
  const [toolRequest,setToolRequest]=useState<{tab:string;sequence:number}>();
  const searchHit=useRef<SearchMatch|undefined>(undefined);
  const [meetings, setMeetings] = useState<MeetingSummary[]>([]);
  const rowMutation=useRef(false);
  const [rowBusy,setRowBusy]=useState<string|null>(null),[rowError,setRowError]=useState("");
  const [undoTrash,setUndoTrash]=useState<{id:string;title:string}|null>(null);
  const [detailSection,setDetailSection]=useState("notes");
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<MeetingDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [playback,setPlayback]=useState<PlaybackSelection>(),[playing,setPlaying]=useState(''),[playhead,setPlayhead]=useState<{sessionId:string;source:string;sample:number}>(),[timelineNotice,setTimelineNotice]=useState('');
  const [showTranscript, setShowTranscript] = useState(false);
  const detailNavigation=useRef<HTMLElement>(null);
  useLayoutEffect(()=>{
    const navigation=detailNavigation.current,scroller=navigation?.parentElement;
    if(!navigation||!scroller)return;
    const measure=()=>scroller.style.setProperty('--detail-navigation-height',`${Math.ceil(navigation.getBoundingClientRect().height)}px`);
    measure();
    if(typeof ResizeObserver==='undefined')return;
    const observer=new ResizeObserver(measure);observer.observe(navigation);
    return()=>observer.disconnect();
  },[detail?.id]);
  const [captionReference,setCaptionReference]=useState<{id:string;sequence:number}|null>(null);
  const [transcriptQuery,setTranscriptQuery]=useState("");
  const [transcriptSpeaker,setTranscriptSpeaker]=useState<number|null>(null);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [pendingLeave, setPendingLeave] = useState<"back" | "close" | "cancel-edit" | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [copied, setCopied] = useState(false);
  const [confirmGenerate, setConfirmGenerate] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [notesStyle, setNotesStyle] = useState("topics");
  const [templateDirty,setTemplateDirty]=useState(false);
  const [notesLanguage, setNotesLanguage] = useState<"ko" | "en">("ko");
  const [snapshotReference, setSnapshotReference] = useState<{ id: string; sequence: number } | null>(null);
  const [memoReference,setMemoReference]=useState<string|null>(null);
  const memoEvidence = useRef<HTMLElement>(null);
  useEffect(()=>{if(memoReference){memoEvidence.current?.scrollIntoView?.({block:"center"});memoEvidence.current?.focus({preventScroll:true});}},[memoReference]);
  const annotations = useAnnotationActions(detail?{key:detail.id,meetingId:detail.id,persistent:true}:undefined,detail?.annotations??emptyAnnotations(),next=>{
    if(detail){setDetail(current=>current?.id===detail.id?{...current,annotations:next}:current);onAnnotationsChanged?.(detail.id,next);}
  });
  const annotationCaption = (caption:Caption) => ({key:caption.key??caption.id,parentKey:caption.parentKey,number:caption.speaker_id,status:caption.speaker_status,text:caption.text,time:captionTime(caption.start_sample)});
  const generation = useRef(0);
  const notesTask = useRef(0);
  const createdNotesFocus = useRef<string|null>(null);
  const selectedRef = useRef<string | null>(null);
  const archiveLease=useArchiveLease(true,detail?.captions.flatMap(c=>c.key?[c.key.split(":")[0]]:[])??[],(state,changed)=>{
    const missing=state.retired_caption_keys??[];
    if(!changed&&!state.retired_session_ids.length&&!missing.length)return;
    if(state.retired_session_ids.length||missing.length)setSourceNotice(missing.length?translate("삭제된 전사를 반영했습니다. 작성 중인 내용은 유지됩니다."):translate("기한이 지난 전사를 정리했습니다. 작성 중인 내용은 유지됩니다."));
    if(state.retired_session_ids.length||missing.length)setDetail(current=>current?{...current,review_items:[],recovered_segments:[],captions:current.captions.filter(c=>!c.key||!state.retired_session_ids.includes(c.key.split(":")[0])&&!missing.includes(c.key)),caption_count:current.captions.filter(c=>!c.key||!state.retired_session_ids.includes(c.key.split(":")[0])&&!missing.includes(c.key)).length}:current);
    setPlayhead(undefined);setPlayback(undefined);setPlaying('');
    setSourceEpoch(value=>value+1);setRevision(value=>value+1);
    const identity=selectedRef.current,task=++generation.current;
    if(identity){setDetailLoading(true);setDetailError("");}
    if(identity)void request<MeetingDetail>({op:"get",meeting_id:identity}).then(value=>{
      if(mounted.current&&task===generation.current&&selectedRef.current===identity){
        if(document.activeElement?.closest('.library-transcript'))surface.current?.querySelector<HTMLButtonElement>('.library-transcript-heading button')?.focus({preventScroll:true});
        setDetail(value);
      }
    }).catch(cause=>{if(mounted.current&&task===generation.current)setDetailError(failure(cause));}).finally(()=>{if(mounted.current&&task===generation.current)setDetailLoading(false);});
  },detail?.captions.flatMap(c=>c.key?[c.key]:[])??[]);
  const mounted = useRef(true);
  const surface = useRef<HTMLElement>(null), detailTools = useRef<HTMLDetailsElement>(null);
  useLayoutEffect(()=>{
    if(!importFocus.current||backupBusy)return;
    const target=surface.current?.querySelector<HTMLElement>('.library-search input')??surface.current?.querySelector<HTMLElement>('.preparation-tabs button[aria-pressed="true"]');
    if(target&&!target.closest('[inert]')){importFocus.current=false;target.focus({preventScroll:true});target.scrollIntoView?.({block:'nearest'});}
  },[backupBusy,backupEpoch]);
  useLayoutEffect(()=>{if(toolRequest&&detailTools.current)detailTools.current.open=true;},[toolRequest?.sequence]);
  const closeHandler = useRef(() => {});
  closeHandler.current = () => leave("close");
  const backHandler = useRef(() => {});
  backHandler.current = () => { if (selectedRef.current) leave("back"); };
  useEffect(() => {
    const opener = returnFocus ?? document.activeElement as HTMLElement | null;
    const root = surface.current;
    if (!root) return;
    const unregister = registerFocusModal(root);
    const focusable = () => {const modal=root?.querySelector<HTMLDialogElement>('dialog[open]')??root;return modal?dialogTabStops(modal):[];};
    (root?.querySelector<HTMLElement>('.library-search input') ?? focusable()[0])?.focus();
    const key = (event: KeyboardEvent) => {
      if (!ownsDialogFocus(root)) return;
      if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "f") {
        const searchField = root.querySelector<HTMLInputElement>('.library-search input, .preparations-workspace input[type="search"]');
        if (searchField && !searchField.disabled && !searchField.closest('[inert]')) {
          event.preventDefault();
          searchField.focus();
          searchField.select();
          return;
        }
        if (selectedRef.current && !root.querySelector('dialog[open]')) {
          event.preventDefault();
          setShowTranscript(true);
          setDetailSection("transcript");
          window.setTimeout(() => {
            const field = root.querySelector<HTMLInputElement>('.transcript-inline-filter input');
            if (field && !field.disabled && !field.closest('[inert]')) {
              field.scrollIntoView?.({ block: "center" });
              field.focus();
              field.select();
            }
          }, 0);
        }
        return;
      }
      if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key === "[" && selectedRef.current && !root.querySelector('dialog[open]')) {
        event.preventDefault();
        backHandler.current();
        return;
      }
      if (!event.metaKey && !event.ctrlKey && !event.altKey && !event.isComposing && (event.key === "ArrowDown" || event.key === "ArrowUp") && !selectedRef.current && !root.querySelector('dialog[open]')) {
        const active = document.activeElement as HTMLElement | null;
        const rows = Array.from(root.querySelectorAll<HTMLButtonElement>('.library-list button.library-open-meeting:not(:disabled)'));
        if (rows.length > 0 && active) {
          if (active.matches('.library-search input') && event.key === "ArrowDown") {
            event.preventDefault();
            rows[0].focus();
            rows[0].scrollIntoView?.({ block: "nearest" });
            return;
          }
          const idx = rows.indexOf(active as HTMLButtonElement);
          if (idx >= 0) {
            event.preventDefault();
            if (event.key === "ArrowDown") {
              const next = rows[Math.min(rows.length - 1, idx + 1)];
              next.focus();
              next.scrollIntoView?.({ block: "nearest" });
            } else if (idx === 0) {
              root.querySelector<HTMLInputElement>('.library-search input')?.focus();
            } else {
              const prev = rows[idx - 1];
              prev.focus();
              prev.scrollIntoView?.({ block: "nearest" });
            }
            return;
          }
        }
      }
      if (event.key === "Escape") { if (event.isComposing) return; event.preventDefault(); event.stopPropagation(); closeHandler.current(); }
      if (event.key !== "Tab") return;
      const elements = focusable();
      if (!elements.length) { event.preventDefault(); root?.focus(); return; }
      const first = elements[0], last = elements[elements.length - 1];
      if (event.shiftKey && (document.activeElement === first || !root?.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !root?.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    };
    const focus = (event: FocusEvent) => { if (ownsDialogFocus(root) && event.target instanceof Node && !root?.contains(event.target)) focusable()[0]?.focus(); };
    document.addEventListener("keydown", key);
    document.addEventListener("focusin", focus);
    return () => { document.removeEventListener("keydown", key); document.removeEventListener("focusin", focus); unregister(); queueMicrotask(() => { if (opener?.isConnected && !surface.current?.isConnected) opener.focus(); }); };
  }, []);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; generation.current += 1; }; }, []);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setListError("");
    const epoch=++listEpoch.current;
    setListMoreError("");setListMoreBusy(false);
    const load=()=>reader.current!.list(query,{...filters}).then((result) => {
      if (!cancelled&&epoch===listEpoch.current) {setMeetings(result.items);setListPage({cursor:result.next_cursor,version:result.source_version,total:result.total});}
    }).catch((error) => {
      if (!cancelled) setListError(failure(error));
    }).finally(() => { if (!cancelled) setLoading(false); });
    let timer:number|undefined;
    if(query)timer=window.setTimeout(load,250);else void load();
    return () => { cancelled = true;if(timer!==undefined)window.clearTimeout(timer); };
  }, [query, revision, filters]);
  useEffect(()=>{
    if(selected||!meetings.some(m=>["awaiting","queued","running"].includes(m.auto_notes?.state??"")))return;
    let alive=true;const epoch=listEpoch.current;const timer=window.setInterval(()=>{void reader.current!.list(query,{...filters}).then(page=>{if(alive&&epoch===listEpoch.current){setMeetings(old=>page.source_version===listPage.version?[...page.items,...old.slice(page.items.length)]:page.items);setListPage(previous=>page.source_version===previous.version?{...previous,total:page.total}:{cursor:page.next_cursor,version:page.source_version,total:page.total});}}).catch(()=>{});},2500);
    return()=>{alive=false;window.clearInterval(timer);};
  },[selected,query,filters,listPage.version,meetings.some(m=>["awaiting","queued","running"].includes(m.auto_notes?.state??""))]);
  useEffect(()=>{let alive=true;archiveRequest<Catalog>("catalog").then(value=>{if(alive&&Array.isArray(value?.folders)&&Array.isArray(value?.tags))setCatalog(value);}).catch(()=>{});return()=>{alive=false;};},[revision]);

  useEffect(() => {
    const target = selected ? surface.current?.querySelector<HTMLElement>(".library-heading button") : preparationsOpen ? preparationReturn.current?.isConnected?preparationReturn.current:surface.current?.querySelector<HTMLElement>('.preparation-editor')??surface.current?.querySelector<HTMLElement>('.preparations-workspace input[type="search"]') : collectionReturn.current?.isConnected?collectionReturn.current:surface.current?.querySelector<HTMLElement>('.library-search input');
    target?.focus();
    if(!selected&&collectionReturn.current){collectionReturn.current.scrollIntoView?.({block:"center"});collectionReturn.current=null;}
    if(!selected&&preparationsOpen)target?.scrollIntoView?.({block:"center"});
  }, [selected]);
  useEffect(() => { if (editing) surface.current?.querySelector<HTMLTextAreaElement>("textarea")?.focus(); }, [editing]);

  // A recording can finish while the collection stays open. Refresh only that
  // recording, and invalidate overlapping responses or navigation immediately.
  useEffect(() => {
    if (!selected || detail?.status !== "recording" || editing || busy) return;
    let cancelled = false;
    let latest = 0;
    const epoch = generation.current;
    const refresh = async () => {
      const order = ++latest;
      try {
        const result = await request<MeetingDetail>({ op: "get", meeting_id: selected });
        if (!cancelled && epoch === generation.current && order === latest) {
          setDetail((previous) => previous?.id === result.id ? { ...result, notes: previous.notes } : previous);
        }
      } catch (error) {
        if (!cancelled && epoch === generation.current && order === latest) setDetailError(failure(error));
      }
    };
    void refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [selected, detail?.status, active, editing, busy]);

  // Refresh in place: keep loaded pages, mounted row controls, and keyboard focus.
  async function refreshRows(epoch:number,targetCount:number){
    const first=await reader.current!.list(query,{...filters});
    let items=first.items,cursor=first.next_cursor;
    while(cursor&&items.length<targetCount){
      const page=await reader.current!.list(query,{...filters},cursor);
      if(page.source_version!==first.source_version)throw new Error(translate("목록이 변경되었습니다. 새로고침해 주세요."));
      items=[...items,...page.items.filter(item=>!items.some(previous=>previous.id===item.id))];cursor=page.next_cursor;
    }
    if(mounted.current&&epoch===listEpoch.current){setMeetings(items);setListPage({cursor,version:first.source_version,total:first.total});}
  }
  async function quickAction(meeting:MeetingSummary|{id:string;title:string},action:"favorite"|"trash"|"restore"){
    if(rowMutation.current||interactionBusy||("status" in meeting&&meeting.status==="recording"&&action!=="favorite"))return;
    rowMutation.current=true;setRowBusy(meeting.id);setRowError("");
    const epoch=++listEpoch.current,targetCount=meetings.length;setListMoreBusy(false);
    const opener=document.activeElement as HTMLElement|null;
    const index=meetings.findIndex(item=>item.id===meeting.id);
    const neighbor=meetings[index+1]?.id??meetings[index-1]?.id;
    try{
      if(action==="favorite"){
        const current=meeting as MeetingSummary;
        const next=await archiveRequest<ArchiveFields>("update_metadata",{meeting_id:meeting.id,expected_revision:current.metadata_revision??0,patch:{favorite:!current.favorite}});
        if(mounted.current&&epoch===listEpoch.current){setMeetings(old=>old.flatMap(item=>item.id!==meeting.id?[item]:filters.favorite&&!next.favorite?[]:[{...item,...next}]));setCollectionNotice(next.favorite?translate("즐겨찾기에 추가했습니다."):translate("즐겨찾기를 해제했습니다."));}
      }else{
        await archiveRequest(action==="trash"?"trash":"restore_trash",{meeting_id:meeting.id});
        if(mounted.current){setUndoTrash(action==="trash"?{id:meeting.id,title:meeting.title}:null);setQuestionScope(old=>old.filter(item=>item.id!==meeting.id));setCollectionNotice(action==="trash"?translate("‘{title}’ 회의를 휴지통으로 옮겼습니다.",{title:meeting.title}):translate("회의를 복원했습니다."));}
        if(mounted.current&&epoch===listEpoch.current)setMeetings(old=>old.filter(item=>item.id!==meeting.id));
      }
      if(mounted.current&&epoch===listEpoch.current){
        // A removed row has no focus target; move to its neighbor, never interrupt a new focus choice.
        requestAnimationFrame(()=>{if(!mounted.current||epoch!==listEpoch.current||opener?.isConnected||document.activeElement!==document.body)return;const rows=Array.from(surface.current?.querySelectorAll<HTMLElement>("[data-meeting-id]")??[]);(rows.find(row=>row.dataset.meetingId===neighbor)?.querySelector<HTMLButtonElement>(".library-open-meeting")??surface.current?.querySelector<HTMLInputElement>('.library-search input'))?.focus();});
        try{await refreshRows(epoch,targetCount);}catch(cause){if(mounted.current&&epoch===listEpoch.current)setRowError(translate("변경은 저장되었습니다. {error}",{error:failure(cause)}));}
      }
      const nextCatalog=await archiveRequest<Catalog>("catalog").catch(()=>null);if(mounted.current&&Array.isArray(nextCatalog?.folders)&&Array.isArray(nextCatalog?.tags))setCatalog(nextCatalog);
    }catch(cause){if(mounted.current)setRowError(failure(cause));}
    finally{rowMutation.current=false;if(mounted.current)setRowBusy(null);}
  }
  function syncDetailSection(scroller:HTMLElement){
    const navHeight=detailNavigation.current?.getBoundingClientRect().height??64;
    const threshold=scroller.getBoundingClientRect().top+navHeight+28;
    const candidates:[string,string][]=[
      ["notes",".detail-action-toolbar"],
      ["media",".timeline-media"],
      ["transcript",".library-transcript-heading"],
      ["tools",".detail-secondary-toolbar"],
    ];
    let current="notes";
    for(const [key,selector] of candidates){
      const el=scroller.querySelector<HTMLElement>(selector);
      if(!el)continue;
      const rect=el.getBoundingClientRect();
      if(rect.width===0&&rect.height===0)continue;
      if(rect.top<=threshold)current=key;
    }
    setDetailSection(prev=>prev===current?prev:current);
  }
  function jumpDetail(section:string){
    setDetailSection(section);
    if(section==="transcript")setShowTranscript(true);
    if(section==="tools"&&detailTools.current)detailTools.current.open=true;
    requestAnimationFrame(()=>{
      const selector=section==="notes"?".detail-action-toolbar":section==="transcript"?".library-transcript-heading button":section==="media"?".timeline-media":".detail-secondary-toolbar";
      const target=surface.current?.querySelector<HTMLElement>(selector);
      const scroller=target?.closest<HTMLElement>(".library-scroll");
      if(target&&scroller){
        const navigation=scroller.querySelector<HTMLElement>(".detail-navigation");
        scroller.scrollTo?.({top:Math.max(0,target.getBoundingClientRect().top-scroller.getBoundingClientRect().top+scroller.scrollTop-(navigation?.offsetHeight??0)-12),behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
      }
      target?.focus({preventScroll:true});
    });
  }
  async function moreMeetings(){
    if(!listPage.cursor||listMoreBusy||loading)return;
    const epoch=listEpoch.current;setListMoreBusy(true);setListMoreError("");
    try{const page=await reader.current!.list(query,{...filters},listPage.cursor);if(mounted.current&&epoch===listEpoch.current){setMeetings(old=>[...old,...page.items.filter(item=>!old.some(p=>p.id===item.id))]);setListPage({cursor:page.next_cursor,version:page.source_version,total:page.total});}}
    catch(cause){if(mounted.current&&epoch===listEpoch.current){if(cause instanceof ApiRequestError&&cause.code==='stale_cursor'){setCollectionNotice(translate("목록이 변경되어 새로 불러왔습니다."));setRevision(v=>v+1);}else setListMoreError(failure(cause));}}
    finally{if(mounted.current&&epoch===listEpoch.current)setListMoreBusy(false);}
  }
  async function loadSection(section:Section,reference?:string,at?:PageAt){
    const current=detail,epoch=generation.current;
    if(!current?.page_state||pageInFlight.current)return;
    const version=current.page_state.source_version,cursor=reference||at?null:current.page_state.cursors[section];
    if(!reference&&!at&&!cursor)return;
    const owner=++pageTask.current;pageInFlight.current=owner;setSectionBusy(section);setSectionError("");
    try{const page=await reader.current!.page(current.id,section,version,cursor,reference,at);if(mounted.current&&epoch===generation.current)setDetail(old=>old?.id===current.id?appendSection(old,section,page,!!reference||!!at):old);}
    catch(cause){if(mounted.current&&epoch===generation.current){
      if(cause instanceof ApiRequestError&&cause.code==='stale_cursor'){
        try{const fresh=await reader.current!.meeting(current.id);if(mounted.current&&epoch===generation.current){setDetail(old=>old?.id===current.id?mergeMeetingDetail(old,fresh):old);setSourceNotice(translate("기록이 변경되어 최신 내용을 불러왔습니다."));}}
        catch(error){if(mounted.current&&epoch===generation.current)setSectionError(failure(error));}
      }else setSectionError(failure(cause));
    }}finally{if(pageInFlight.current===owner)pageInFlight.current=0;if(mounted.current&&epoch===generation.current)setSectionBusy(null);}
  }
  function openMeeting(id: string, hit?:SearchMatch) {
    setDetailSection("notes");
    searchHit.current=hit;
    setToolRequest(undefined);
    pageInFlight.current=0;pageTask.current+=1;
    const sequence = ++generation.current;
    selectedRef.current = id;
    setSelected(id);
    setDetail(null);
    setSectionBusy(null);setSectionError("");
    setDetailError("");
    setDetailLoading(true);
    setBusy(null);
    setEditing(false);
    setConfirmDelete(false);
    setConfirmGenerate(false);
    setCancelling(false);
    setShowTranscript(false);
    setCaptionReference(null);
    autoRefreshPending.current=false;
    setCopied(false);
    setSnapshotReference(null);
    setMemoReference(null);
    request<MeetingDetail>({ op: "get", meeting_id: id }).then((result) => {
      if (mounted.current && generation.current === sequence) {setDetail(result);const f=result.notes_format;setNotesStyle(f?.template?`template:${f.template.id}`:(["topics","structured"].includes(f?.style??"")?f!.style!:"topics"));setNotesLanguage(f?.language??"ko");}
    }).catch((error) => {
      if (mounted.current && generation.current === sequence) setDetailError(failure(error));
    }).finally(() => {
      if (mounted.current && generation.current === sequence) setDetailLoading(false);
    });
  }
  useEffect(()=>{
    if(!autoRefreshPending.current||!selected||!detail||editing||metadataDirty||templateDirty||busy||interactionBusy)return;
    let alive=true;const sequence=generation.current;
    request<MeetingDetail>({op:"get",meeting_id:selected}).then(next=>{
      if(alive&&sequence===generation.current){autoRefreshPending.current=false;receiveDetail(next);setNotesLanguage(next.notes_format?.language??"ko");setRevision(v=>v+1);}
    }).catch(error=>{if(alive){autoRefreshPending.current=false;setDetailError(failure(error));}});
    return()=>{alive=false;};
  },[autoRefresh,selected,editing,metadataDirty,templateDirty,busy,interactionBusy]);
  // Only the initial explicit navigation is applied; later events cannot replace an editor.
  useEffect(() => { if (initialMeetingId) openMeeting(initialMeetingId); }, []);
  useEffect(()=>{if(!calendarRequest)return;if(editing||metadataDirty||templateDirty||busy||interactionBusy||unsafePreparation){setCollectionNotice(translate("작성 중인 내용을 저장한 뒤 예정 회의를 열어 주세요."));return;}setSelected(null);setDetail(null);setCalendarOpen(true);setPreparationsOpen(false);setGlossaryOpen(false);},[calendarRequest]);
  function leave(destination: "back" | "close" | "cancel-edit", discard = false) {
    if (busy === "generate" || interactionBusy) return;
    if (!discard && ((editing && draft !== (detail?.notes ?? "")) || (destination !== "cancel-edit" && (metadataDirty||templateDirty||(unsafePreparation&&destination==="close"))))) {
      setPendingLeave(destination);
      return;
    }
    setPendingLeave(null);
    setConfirmGenerate(false);
    setEditing(false);
    if (destination === "cancel-edit") return;
    generation.current += 1;
    selectedRef.current = null;
    if (destination === "close") onClose();
    else { setSelected(null); setDetail(null); setBusy(null); setRevision((value) => value + 1); }
  }
  async function updateNotes(operation: "generate" | "save_notes", overrideDetail?: MeetingDetail) {
    const current = overrideDetail ?? detail;
    if (!current || busy || (!overrideDetail && interactionBusy) || (operation === "generate" && (active || current.status === "recording"))) return;
    const sequence = generation.current;
    const task = ++notesTask.current;
    setBusy(operation);
    setConfirmGenerate(false);
    setCancelling(false);
    setDetailError("");
    setCopied(false);
    try {
      const result = await request<Partial<MeetingDetail> & { notes: string }>({ op: operation, meeting_id: current.id, ...(operation === "save_notes" ? { notes: draft, ...(current.notes_revision!==undefined?{expected_revision:current.notes_revision}:{}) } : { ...(notesStyle.startsWith("template:")?{style:"template" as const,template_id:notesStyle.slice(9)}:{style:notesStyle as "topics"|"structured"}), language: notesLanguage }) });
      if (mounted.current && sequence === generation.current && task === notesTask.current && selectedRef.current === current.id) {
        const focus=document.activeElement;
        if(operation==="generate"&&!current.notes&&result.notes&&(focus===document.body||focus===surface.current||focus?.getAttribute("aria-label")===translate("정리 중…")||focus?.closest(".library-generation")))createdNotesFocus.current=current.id;
        setDetail(previous=>previous?.id===current.id?mergeMeetingDetail(previous,{...current,...result}):previous);
        setEditing(false);
        setRevision((value) => value + 1);
      }
    } catch (error) {
      if (mounted.current && sequence === generation.current && task === notesTask.current) setDetailError(failure(error));
    } finally {
      if (mounted.current && sequence === generation.current && task === notesTask.current) { setBusy(null); setCancelling(false); }
    }
  }
  async function cancelNotes() {
    if (busy !== "generate" || cancelling) return;
    const sequence = generation.current;
    const task = notesTask.current;
    setCancelling(true);
    try {
      await invoke("cancel_notes");
      // The generation promise owns completion and unlocks navigation.
    } catch (error) {
      if (mounted.current && sequence === generation.current && task === notesTask.current) { setDetailError(failure(error)); setCancelling(false); }
    }
  }
  const receiveDetail = (value:unknown) => {
    const incoming=value as MeetingDetail;
    setDetail(previous=>previous?.id===incoming.id?mergeMeetingDetail(previous,incoming):previous);
    setRevision(value=>value+1);
  };
  async function trashMeeting(restore=false) {
    if(!detail||busy||annotations.saving||detail.status==="recording")return;
    const sequence=generation.current;setBusy("trash");setDetailError("");
    try {await request({op:restore?"restore_trash":"trash",meeting_id:detail.id});if(mounted.current&&sequence===generation.current){setCollectionNotice(restore?translate("회의를 복원했습니다."):translate("회의를 휴지통으로 옮겼습니다."));if(!restore)setQuestionScope(old=>old.filter(m=>m.id!==detail.id));if(restore)setFilters(previous=>({...previous,trash:false}));leave("back",true);}}
    catch(error){if(mounted.current&&sequence===generation.current)setDetailError(failure(error));}
    finally{if(mounted.current&&sequence===generation.current)setBusy(null);}
  }
  async function deleteMeeting() {
    if (!detail || busy || annotations.saving || detail.status === "recording") return;
    const sequence = generation.current;
    setBusy("delete");
    setDetailError("");
    try {
      await request({ op: "delete", meeting_id: detail.id });
      forgetQuestionDrafts(detail.id);
      setQuestionScope(old=>old.filter(m=>m.id!==detail.id));
      try {localStorage.removeItem(`yeoul-memo-recovery:${detail.id}`);} catch {}
      if (mounted.current && sequence === generation.current) leave("back", true);
    } catch (error) {
      if (mounted.current && sequence === generation.current) setDetailError(failure(error));
    } finally {
      if (mounted.current && sequence === generation.current) setBusy(null);
    }
  }
  async function copyNotes() {
    if (!detail?.notes || busy) return;
    const sequence = generation.current;
    setDetailError("");
    try {
      await invoke("copy_notes", { text: detail.notes });
      if (mounted.current && sequence === generation.current) setCopied(true);
    } catch (error) {
      if (mounted.current && sequence === generation.current) setDetailError(failure(error));
    }
  }
  async function snapshotDeleted(id: string) {
    const meetingId = selectedRef.current, sequence = generation.current;
    if (!meetingId) return;
    setDetail((previous) => previous?.id === meetingId ? {
      ...previous,
      snapshots: previous.snapshots?.filter((item) => item.id !== id),
      available_references: previous.available_references?.filter(reference=>reference!==id),
      notices: previous.notes?.includes(`[${id}]`) ? [...new Set([...previous.notices, translate("정리본이 인용한 화면 [{id}]이 삭제되었습니다. 해당 근거를 다시 확인해 주세요.", { id })])] : previous.notices,
    } : previous);
    try {
      const refreshed = await request<MeetingDetail>({ op: "get", meeting_id: meetingId });
      if (mounted.current && sequence === generation.current && selectedRef.current === meetingId) {
        // Refresh server notices only. Notes and an open editor may have changed
        // while this request was in flight.
        setDetail((previous) => previous?.id === meetingId ? { ...previous, notices: refreshed.notices } : previous);
      }
    } catch (cause) {
      if (mounted.current && sequence === generation.current && selectedRef.current === meetingId) setDetailError(translate("화면은 삭제했지만 기록 알림을 새로 불러오지 못했습니다. {error}", { error: failure(cause) }));
    }
  }
  useEffect(()=>{setPlayback(undefined);setPlaying('');setPlayhead(undefined);setTimelineNotice('');setTranscriptQuery('');setTranscriptSpeaker(null);},[detail?.id]);
  const timelineCaption=playhead?playingCaption(detail?.captions??[],playhead.sessionId,playhead.source,playhead.sample):undefined;
  const timelineScreen=playhead?alignedScreen(detail?.snapshots??[],playhead.sessionId,playhead.sample):undefined;
  function selectTimeline(sessionId:string|undefined,source:string,sample:number){
    setPlaying('');
    setPlayhead(sessionId?{sessionId,source,sample}:undefined);
    setTimelineNotice(sessionId?'':translate('이전 기록에는 연결 기준 미디어 정렬 정보가 없습니다.'));
    if(sessionId){setPlayback(previous=>({sessionId,source,sample,sequence:(previous?.sequence??0)+1,play:true}));window.setTimeout(()=>{const player=surface.current?.querySelector<HTMLElement>('.timeline-media');player?.scrollIntoView?.({block:'center'});player?.focus({preventScroll:true});},0);}
  }
  async function openReference(id: string) {
    if(detail?.page_state&&id.startsWith("C")&&!detail.captions.some(c=>c.id===id))await loadSection("captions",id);
    if(detail?.page_state&&id.startsWith("S")&&!detail.snapshots?.some(c=>c.id===id))await loadSection("snapshots",id);
    if (id.startsWith("N")) {setMemoReference(id);return;}
    if (id.startsWith("S")) { setSnapshotReference((previous) => ({ id, sequence: (previous?.sequence ?? 0) + 1 })); return; }
    const caption=detail?.captions.find(c=>c.id===id);if(caption)selectTimeline(caption.session_id,caption.source,caption.start_sample);
    setTranscriptQuery('');
    setTranscriptSpeaker(null);
    setShowTranscript(true);
    setCaptionReference(previous=>({id,sequence:(previous?.sequence??0)+1}));
  }
  useLayoutEffect(()=>{
    if(!showTranscript||!captionReference)return;
    const node=surface.current?.querySelector<HTMLElement>(`[data-caption-id="${captionReference.id}"]`);
    node?.scrollIntoView?.({block:"center"});node?.focus({preventScroll:true});
  },[showTranscript,captionReference,detail?.id,detail?.captions]);
  useEffect(()=>{
    const hit=searchHit.current;if(!detail||detailLoading||!hit)return;searchHit.current=undefined;
    if(hit.reference)openReference(hit.reference);
    else if(hit.kind==="memo"||hit.kind==="speakers")setToolRequest({tab:hit.kind==="memo"?"memo":"speakers",sequence:Date.now()});
    else if(hit.kind==="notes")window.setTimeout(()=>{const node=surface.current?.querySelector<HTMLElement>(".library-notes");node?.scrollIntoView?.({block:"center"});node?.focus({preventScroll:true});},0);
  },[detail?.id,detailLoading]);
  useLayoutEffect(()=>{
    if(!busy&&detail?.id===createdNotesFocus.current&&detail.notes&&!editing){createdNotesFocus.current=null;surface.current?.querySelector<HTMLElement>(".library-notes")?.focus({preventScroll:true});}
  },[busy,detail?.id,detail?.notes,editing]);
  const generateControl = detail && <button className={detail.notes?"regenerate-notes":"library-primary"} title={detail.notes?t("다시 정리"):t("회의록 만들기")} aria-label={busy === "generate" ? t("정리 중…") : detail.notes ? t("다시 정리") : t("회의록 만들기")} disabled={(Boolean(busy)||interactionBusy) || editing || templateDirty || active || detail.status === "recording" || detail.caption_count === 0 || detail.trashed_at!=null} onClick={() => detail.notes ? setConfirmGenerate(true) : updateNotes("generate")}><RefreshCw size={20} className={busy === "generate" ? "library-spinning" : ""} aria-hidden="true" /><span>{busy === "generate" ? t("정리 중…") : detail.notes?t("다시 정리"):t("회의록 만들기")}</span></button>;
  return <section className="meeting-library" aria-label={t("회의록 모음")} role="dialog" aria-modal="true" ref={surface} tabIndex={-1}>
    <header className="library-heading" inert={backupBusy}>
      {selected ? <button aria-label={t("회의록 목록으로")} title={t("목록으로 · ⌘[")} aria-keyshortcuts="Meta+[ Control+[" disabled={busy === "generate" || interactionBusy} onClick={() => leave("back")}><ArrowLeft size={18} aria-hidden="true"/><span>{t("목록")}</span></button> : <BookOpen size={18} aria-hidden="true" />}
      <h1 className={selected?"sr-only":undefined}>{selected ? t("회의 기록") : glossaryOpen?t("용어 사전"):calendarOpen?t("예정 회의"):preparationsOpen?t("회의 준비"):t("보관함")}</h1>
      <LibraryWindowButton/><button className="library-close" aria-label={t("회의록 닫기")} disabled={busy === "generate" || interactionBusy} onClick={() => leave("close")}><X size={17} /></button>
    </header>
    {sourceNotice&&<span className="sr-only" role="status">{sourceNotice}</span>}
    {archiveLease.error&&<div className="library-error" role="alert">{archiveLease.error}<button onClick={archiveLease.retry}>{t("다시 확인")}</button></div>}
    {pendingLeave && <div className="library-confirm" role="alert">
      <p>{t("저장하지 않은 수정 내용이 있습니다. 변경 내용을 버릴까요?")}</p>
      <div><button onClick={() => setPendingLeave(null)}>{t("계속 수정")}</button><button onClick={() => leave(pendingLeave, true)}>{t("수정 내용 버리기")}</button></div>
    </div>}
    {!selected&&<div className="library-toolbar"><div className="preparation-tabs" inert={backupBusy} role="group" aria-label={t("보관함 화면")}><button aria-label={t("지난 회의")} title={t("지난 회의")} aria-pressed={!preparationsOpen&&!calendarOpen&&!glossaryOpen} disabled={interactionBusy||unsafePreparation} onClick={()=>{setCalendarOpen(false);setPreparationsOpen(false);setGlossaryOpen(false);}}><BookOpen size={20} aria-hidden="true"/><span>{t("회의")}</span></button><button aria-label={t("회의 준비")} title={t("회의 준비")} aria-pressed={preparationsOpen&&!calendarOpen&&!glossaryOpen} disabled={interactionBusy} onClick={()=>{setCalendarOpen(false);setGlossaryOpen(false);setPreparationsOpen(true);}}><NotebookPen size={20} aria-hidden="true"/><span>{t("준비")}</span></button><button aria-label={t("예정 회의")} title={t("예정 회의")} aria-pressed={calendarOpen&&!glossaryOpen} disabled={interactionBusy||unsafePreparation} onClick={()=>{setPreparationsOpen(false);setGlossaryOpen(false);setCalendarOpen(true);}}><CalendarDays size={20} aria-hidden="true"/><span>{t("일정")}</span></button><button aria-label={t("용어 사전")} title={t("용어 사전")} aria-pressed={glossaryOpen} disabled={interactionBusy||unsafePreparation} onClick={()=>{setPreparationsOpen(false);setCalendarOpen(false);setGlossaryOpen(true);}}><Languages size={20} aria-hidden="true"/><span>{t("용어")}</span></button></div><div className="library-toolbar-actions"><button className="library-utilities-toggle" aria-label={utilitiesOpen?t("질문·백업 도구 접기"):t("질문·백업 도구 열기")} aria-expanded={utilitiesOpen} disabled={interactionBusy} onClick={event=>{event.currentTarget.focus();setUtilitiesOpen(value=>!value);}} title={t("질문·백업 도구")}><MoreHorizontal size={20} aria-hidden="true"/></button>{!preparationsOpen&&!calendarOpen&&!glossaryOpen&&<button title={t("선택한 회의에 질문")} aria-label={questionScope.length?t("선택한 회의에 질문 · {count}개 선택",{count:questionScope.length}):t("선택한 회의에 질문")} aria-expanded={questionSelectionOpen} disabled={interactionBusy} onClick={()=>setQuestionSelectionOpen(value=>!value)}><MessageCircle size={20} aria-hidden="true"/>{questionScope.length>0&&<span aria-hidden="true">{questionScope.length}</span>}</button>}</div></div>}
    {preparationsOpen&&!calendarOpen&&!glossaryOpen&&<div className="preparations-pane" inert={backupBusy} hidden={!!selected}><MeetingPreparations sourceEpoch={sourceEpoch} openRequest={calendarPreparation} onReady={()=>{if(selected||!preparationReturn.current)return;const prior=preparationReturn.current,target=prior.isConnected?prior:Array.from(surface.current?.querySelectorAll<HTMLElement>('[data-preparation-source]')??[]).find(node=>node.dataset.preparationSource===preparationReferenceKey.current)??surface.current?.querySelector<HTMLElement>('.preparation-editor');target?.focus();target?.scrollIntoView?.({block:"center"});preparationReturn.current=target??null;}} visible={!selected&&!backupBusy} disabled={active||backupBusy||retentionBusy} initialSources={questionScope} onBusy={setQuestionBusy} onUnsafeDraft={setUnsafePreparation} onApply={onApplyPreparation} onReference={source=>{preparationReturn.current=document.activeElement as HTMLElement|null;preparationReferenceKey.current=source.id+source.quote;openMeeting(source.meeting_id,source.kind==='preparation'?undefined:{kind:source.kind==='personal_note'?'memo':source.kind==='screen'?'screen':'transcript',snippet:source.quote,...(source.kind!=='personal_note'?{reference:source.reference}:{})});}}/></div>}
    {calendarOpen&&!glossaryOpen&&!selected&&<CalendarMeetings disabled={active||backupBusy||retentionBusy} onBusy={setQuestionBusy} onPrepare={(value,notice)=>{setCalendarPreparation(previous=>({id:value.id,sequence:(previous?.sequence??0)+1,notice}));setCalendarOpen(false);setGlossaryOpen(false);setPreparationsOpen(true);}} onApply={onApplyPreparation}/>}
    {glossaryOpen&&!selected&&<div className="preparations-pane" inert={backupBusy}><GlossaryManager disabled={active||backupBusy||retentionBusy} onBusy={setQuestionBusy}/></div>}
    <section className="library-utilities" hidden={!!selected||calendarOpen||glossaryOpen} aria-label={t("보관함 도구")}>

      <div className="library-utilities-body" hidden={!utilitiesOpen}>
        <div className="archive-management-tools">
        {!selected&&<ArchiveBackup key={backupEpoch} onImported={()=>{importFocus.current=true;setQuestionScope([]);setRevision(value=>value+1);setBackupEpoch(value=>value+1);setCollectionNotice(translate("가져온 회의로 목록을 갱신했습니다."));}} disabled={active||questionBusy||retentionBusy} onBusy={setBackupBusy} onRestored={()=>{try{sessionStorage.setItem("yeoul-open-library","1");}catch{}window.location.reload();}}/>}
        <TranscriptRetention disabled={active||backupBusy||questionBusy} onBusy={setRetentionBusy}/>
        </div>
        {!preparationsOpen&&!glossaryOpen&&<div className="collection-workspace" inert={backupBusy} hidden={!!selected}><CollectionQuestions sourceEpoch={sourceEpoch} filters={filters} search={query} disabled={active||backupBusy||retentionBusy} onBusy={setQuestionBusy} onReference={source=>{collectionReturn.current=document.activeElement as HTMLElement|null;openMeeting(source.meeting_id,{kind:source.kind==="personal_note"?"memo":source.kind==="screen"?"screen":"transcript",snippet:source.quote,...(source.kind!=="personal_note"?{reference:source.reference}:{})});}}/></div>}
      </div>
    </section>
    {!selected ? preparationsOpen||calendarOpen||glossaryOpen?null:<MeetingListPane
      active={active}
      backupBusy={backupBusy}
      interactionBusy={interactionBusy}
      loading={loading}
      query={query}
      onQueryChange={setQuery}
      onRefresh={() => setRevision((value) => value + 1)}
      collectionNotice={collectionNotice}
      onCollectionNotice={setCollectionNotice}
      undoTrash={undoTrash}
      rowBusy={rowBusy}
      rowError={rowError}
      filters={filters}
      onFiltersChange={setFilters}
      catalog={catalog}
      questionSelectionOpen={questionSelectionOpen}
      questionScope={questionScope}
      onQuestionScopeChange={setQuestionScope}
      sourceEpoch={sourceEpoch}
      onQuestionBusy={setQuestionBusy}
      listError={listError}
      meetings={meetings}
      listPage={listPage}
      listMoreBusy={listMoreBusy}
      listMoreError={listMoreError}
      onMoreMeetings={() => void moreMeetings()}
      onOpenMeeting={openMeeting}
      onQuickAction={(meeting, kind) => void quickAction(meeting, kind)}
    /> : <div className="library-scroll" inert={backupBusy} aria-busy={detailLoading || (Boolean(busy)||interactionBusy)} onScroll={event=>syncDetailSection(event.currentTarget)}>
      {detailLoading && <p className="library-empty library-loading-row" role="status"><LoaderCircle size={20} className="busy-icon" aria-hidden="true"/><span>{t("회의를 불러오는 중…")}</span></p>}
      {detailError && <div className="library-error" role="alert"><p>{detailError}</p>{!detail && <button onClick={() => openMeeting(selected)}>{t("다시 불러오기")}</button>}</div>}
      {detail && <><nav ref={detailNavigation} className="detail-navigation" aria-label={t("회의 상세 바로가기")}>{[["notes",t("회의록")],["transcript",t("원문 전사")],["media",t("녹음·화면")],["tools",t("정보·도구")]].map(([key,label])=><button key={key} aria-current={detailSection===key?"location":undefined} onClick={()=>jumpDetail(key)}>{label}</button>)}</nav><article className="library-detail">
        <h2 tabIndex={-1}>{detail.title || t("제목 없는 회의")}</h2>
        <AutoNotesPanel key={`automatic:${detail.id}`} meetingId={detail.id} initial={detail.auto_notes} canRetry={detail.status==="completed"&&!detail.notes} onRead={()=>{const notes=surface.current?.querySelector<HTMLElement>(".library-notes");notes?.scrollIntoView({block:"start"});notes?.focus({preventScroll:true});}} disabled={detail.trashed_at!=null} onCompleted={()=>{autoRefreshPending.current=true;setAutoRefresh(v=>v+1);}}/>
        <p className="library-meta"><time dateTime={new Date(detail.started_at*1000).toISOString()} title={date(detail.started_at,locale)}><span aria-hidden="true">{compactDate(detail.started_at)}</span><span className="sr-only">{date(detail.started_at,locale)}</span></time>{meetingDuration(detail.started_at,detail.ended_at,locale)&&<> · {meetingDuration(detail.started_at,detail.ended_at,locale)}</>}{detail.status!=="completed"&&<> · {statusLabel[detail.status]}</>}<span> · {t("자막 {count}개",{count:detail.caption_count})}</span></p>
        {detail.languages?.length > 0 && <div className="detail-language-badges" aria-label={t("회의 언어")}>{detail.languages.map(code => <span key={code} className="detail-language-pill">{languageLabels[code as Lang] ?? code}</span>)}</div>}
        {(detail.status === "interrupted" || (detail.notices?.length ?? 0) > 0) && <aside className="library-notice">{!detail.transcript_storage?.deleted_at&&<p>{t("전사에 누락이 있을 수 있습니다. 원문을 확인해 주세요.")}</p>}{detail.notices?.map((notice, index) => <p key={index}>{notice}</p>)}</aside>}
        {detail.trashed_at!=null&&<aside className="library-notice">{t("휴지통에 보관 중입니다. 복원하면 다시 편집할 수 있습니다.")}</aside>}
        <div className="detail-action-toolbar" tabIndex={-1} role="group" aria-label={t("회의록 도구")}>
        {memoReference&&<aside className="memo-evidence" ref={memoEvidence} tabIndex={-1} aria-label={t("개인 메모 근거")}><h3>{t("정리 당시의 내 메모 [{id}]",{id:memoReference})}</h3><p>{detail.note_sources?.[memoReference]??t("이 정리본에 저장된 메모 근거가 없습니다.")}</p><button onClick={()=>setMemoReference(null)}>{t("메모 근거 닫기")}</button></aside>}
        <h3 className="detail-notes-title">{t("회의록")}</h3>
        {detail.notes && generateControl}
        <details className="automatic-generation-settings"><summary title={t("정리 형식·언어")} aria-label={t("정리 형식·언어")}><SlidersHorizontal size={20} aria-hidden="true"/><span>{t("정리 형식·언어")}</span></summary>
        <div className="notes-generation-options"><NoteTemplates key={detail.id} value={notesStyle} language={notesLanguage} disabled={(Boolean(busy)||interactionBusy)||editing||detail.trashed_at!=null} snapshot={detail.notes_format?.template} onChange={setNotesStyle} onDirty={setTemplateDirty}/><label><span className="sr-only">{t("작성 언어")}</span><Select aria-label={t("회의록 작성 언어")} value={notesLanguage} disabled={(Boolean(busy)||interactionBusy) || editing || templateDirty || detail.trashed_at!=null} onChange={(event) => setNotesLanguage(event.target.value as "ko" | "en")}><option value="ko">{t("한국어")}</option><option value="en">{t("영어")}</option></Select></label></div>
        </details>
        {confirmGenerate && <div className="library-confirm" role="alert"><p>{t("새 정리본이 완성되면 직접 수정한 내용을 포함한 기존 회의록을 교체합니다. 다시 정리할까요?")}</p><div><button onClick={() => setConfirmGenerate(false)}>{t("기존 정리 유지")}</button><button className="library-primary" disabled={active || (Boolean(busy)||interactionBusy) || detail.status === "recording"} onClick={() => updateNotes("generate")}>{t("새로 정리")}</button></div></div>}
        {busy === "generate" && <div className="library-generation" role="status"><LoaderCircle size={20} className="busy-icon" aria-hidden="true"/><span>{cancelling ? t("정리를 취소하는 중…") : t("전사를 정리하고 있습니다.")}</span><button disabled={cancelling} onClick={cancelNotes}>{cancelling ? t("취소 중…") : t("정리 취소")}</button></div>}
        {!detail.notes && (active || detail.status === "recording") && <p className="library-help">{t("종료 후 정리할 수 있어요.")}</p>}
        {!detail.notes && !active && detail.status !== "recording" && detail.caption_count === 0 && <p className="library-help">{t("저장된 전사가 없어 회의록을 만들 수 없습니다.")}</p>}
        <HelpDisclosure label={t("AI 초안 · 원문 확인")}><p>{t("결정·담당자·일정은 자막·화면 번호와 원문을 확인해 주세요. 화면은 OCR로 읽은 글자를 참고하며 이미지의 의미까지 해석하지 않습니다.")}</p></HelpDisclosure>
        </div>
        {detail.notes && <div className="record-actions library-note-actions">
              {detail.notes && <><button title={t("회의록 수정")} aria-label={t("수정")} onClick={() => { setDraft(detail.notes ?? ""); setEditing(true); setConfirmDelete(false); }} disabled={(Boolean(busy)||interactionBusy)||detail.trashed_at!=null}><Pencil size={18} aria-hidden="true"/><span>{t("수정")}</span></button><button title={copied ? t("복사됨") : t("회의록 복사")} aria-label={copied ? t("복사됨") : t("복사")} data-copied={copied ? "true" : undefined} onClick={copyNotes} disabled={(Boolean(busy)||interactionBusy)}>{copied ? <Check size={20} aria-hidden="true"/> : <Copy size={18} aria-hidden="true"/>}<span>{copied?t("복사됨"):t("복사")}</span></button><button type="button" title={t("회의록 인쇄 · PDF 저장 (⌘P)")} aria-label={t("회의록 인쇄")} disabled={Boolean(busy)||interactionBusy} onClick={() => window.print()}><Printer size={18} aria-hidden="true"/><span>{t("인쇄")}</span></button></>}
        {detail.notes&&<NotesRevision key={`revision:${detail.id}`} meeting={detail} language={notesLanguage} sourceEpoch={sourceEpoch} disabled={active||Boolean(busy)||questionBusy||backupBusy||retentionBusy||editing||metadataDirty||templateDirty||annotations.saving||detail.status==="recording"||detail.trashed_at!=null} onBusy={setRevisionBusy} onApplied={next=>{receiveDetail(next);setNotesStyle("topics");setNotesLanguage(next.notes_format?.language??"ko");}} onReference={id=>{if(id.startsWith("N")){if(detailTools.current)detailTools.current.open=true;setToolRequest({tab:"memo",sequence:Date.now()});}else openReference(id);}}/>}

        </div>}

        {!detail.notes && !editing && <div className="notes-empty-state"><NotebookPen size={28} aria-hidden="true"/><p>{detail.trashed_at!=null ? t("복원 후 회의록을 만들 수 있어요.") : detail.caption_count ? t("저장된 전사로 회의록을 정리해 보세요.") : t("아직 정리할 전사가 없어요.")}</p>{generateControl}</div>}
        {editing ? <div className="library-editor"><label htmlFor="meeting-notes-editor">{t("회의록 수정")}</label><textarea id="meeting-notes-editor" value={draft} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s" && !event.nativeEvent.isComposing) { event.preventDefault(); if (!busy && !interactionBusy && draft !== (detail.notes ?? "")) void updateNotes("save_notes"); } }} disabled={(Boolean(busy)||interactionBusy)} /><div><button onClick={() => leave("cancel-edit")} disabled={(Boolean(busy)||interactionBusy)}>{t("취소")}</button><button className="library-primary" onClick={() => updateNotes("save_notes")} disabled={(Boolean(busy)||interactionBusy) || draft === (detail.notes ?? "")}>{busy === "save_notes" ? t("저장 중…") : t("수정 저장")}</button></div></div>
          : <><div lang={detail.notes_format?.language} role="region" aria-label={t("회의록 본문")} tabIndex={-1} className={`library-notes${detail.notes ? "" : " library-no-notes"}`}>{detail.notes ? <NotesDocument text={detail.notes} titleAlreadyShown={detail.title} onReference={openReference} availableReferences={new Set([...(detail.available_references??[]),...detail.captions.map(c=>c.id),...(detail.snapshots??[]).map(s=>s.id),...Object.keys(detail.note_sources??{}).filter(id=>/^N\d{6,}$/.test(id))])} /> : null}</div>
</>}
        {((detail.review_items?.length??0)>0||(detail.annotations?.bookmarks?.length??0)>0)&&<MeetingReview key={`review:${detail.id}`} meeting={detail} disabled={active||Boolean(busy)||interactionBusy||detail.status==='recording'||detail.trashed_at!=null} onUpdated={receiveDetail} onJump={item=>{if(item.caption_id)openReference(item.caption_id);else selectTimeline(item.session_id,item.source,item.start_sample);}}/>}
        {!!detail.recovered_segments?.length&&<details className="recovered-transcript"><summary><WifiOff size={20} aria-hidden="true"/><span>{t("복구 전사")}</span><span className="disclosure-count">{detail.page_state?.totals.recovered??detail.recovered_segments.length}</span></summary><p>{t("확정 자막과 별도로 복구한 내용입니다.")}</p>{detail.recovered_segments.map(segment=><section key={segment.segment_id}><strong>{segment.source==='mic'?t('마이크'):t('시스템')}</strong><p lang={segment.language}>{segment.text||t('인식된 발화 없음')}</p>{segment.translation&&<p lang={segment.target_language}>{segment.translation}</p>}</section>)}</details>}
        <section className="timeline-media" aria-label={t("음성·전사·화면 함께 검토")} tabIndex={-1}>
        {(playhead||timelineNotice)&&<div className="timeline-selection"><p className="library-help" role="status">{timelineNotice||(!timelineScreen?t('이 연결·구간에 연결된 화면이 없습니다.'):t('선택 구간의 공유 화면'))}</p>{timelineScreen&&<TimelineScreen key={`${detail.id}:${timelineScreen.id}`} meetingId={detail.id} screen={timelineScreen} onExpand={()=>openReference(timelineScreen.id)}/>}{timelineCaption&&<div className="timeline-caption"><strong>{t("연결 {number}",{number:(timelineCaption.session_ordinal??0)+1})} · {timelineCaption.source==='mic'?t('마이크'):t('시스템')} · {captionTime(timelineCaption.start_sample)}</strong><p className="timeline-excerpt" tabIndex={0} lang={timelineCaption.language}>{timelineCaption.text}</p>{timelineCaption.translation&&<p className="timeline-excerpt library-translation" tabIndex={0} lang={timelineCaption.target_language}>{timelineCaption.translation}</p>}</div>}</div>}
        <MeetingAudio selection={playback} onPosition={(sessionId,source,sample)=>{const c=playingCaption(detail.captions,sessionId,source,sample);setPlaying(c?.id??'');setPlayhead({sessionId,source,sample});if(c)setShowTranscript(true);if(detail.page_state){const at={session_id:sessionId,source,sample};const section=!c?'captions':detail.page_state.cursors.snapshots?'snapshots':null;const key=section+':'+sessionId+':'+source+':'+Math.floor(sample/32000);if(section&&timelineRequested.current!==key&&!pageInFlight.current){timelineRequested.current=key;void loadSection(section,undefined,at);}}}} key={`audio:${detail.id}`} meetingId={detail.id} tracks={detail.recordings??[]} languages={detail.languages} canUndoRetranscribe={Boolean(detail.can_undo_retranscribe)} disabled={active||detail.status==="recording"||detail.trashed_at!=null||Boolean(busy)||interactionBusy} onBusy={setQuestionBusy} onRegenerateNotes={(override)=>{setQuestionBusy(false);void updateNotes("generate",override);}} onRetranscribed={(next)=>{++generation.current;receiveDetail(next);setCaptionReference(null);setRevision((value)=>value+1);setSourceEpoch((value)=>value+1);}} onDeleted={()=>{setDetail(previous=>previous?{...previous,recordings:[]}:previous);surface.current?.querySelector<HTMLElement>(".library-detail > h2")?.focus();}}/>
        </section>
        <SnapshotGallery total={detail.page_state?.totals.snapshots} key={detail.id} meetingId={detail.id} snapshots={detail.snapshots ?? []} active={active || detail.status === "recording"} busy={(Boolean(busy)||interactionBusy) || editing || detail.trashed_at!=null} reference={snapshotReference} onDeleted={(id) => void snapshotDeleted(id)} />
        <MeetingTranscriptSection
          detail={detail}
          active={active}
          busy={busy}
          interactionBusy={interactionBusy}
          editing={editing}
          metadataDirty={metadataDirty}
          templateDirty={templateDirty}
          playing={playing}
          showTranscript={showTranscript}
          onToggleTranscript={() => setShowTranscript((value) => !value)}
          transcriptQuery={transcriptQuery}
          onTranscriptQueryChange={setTranscriptQuery}
          transcriptSpeaker={transcriptSpeaker}
          onTranscriptSpeakerChange={setTranscriptSpeaker}
          annotationsSaving={annotations.saving}
          onUpdateAnnotation={annotations.update}
          sectionBusy={!!sectionBusy}
          onLoadMoreCaptions={() => void loadSection("captions")}
          onSelectTimeline={selectTimeline}
          onQuestionBusy={setQuestionBusy}
          onTranscriptDeleted={(next) => {
            ++generation.current;
            receiveDetail(next);
            setCaptionReference(null);
            setRevision((value) => value + 1);
            setSourceEpoch((value) => value + 1);
            onAnnotationsChanged?.(next.id, next.annotations ?? emptyAnnotations());
          }}
          onError={setDetailError}
        />
        {detail.page_state&&<div className="archive-page-controls" role="group" aria-label={t("추가 기록 불러오기")}>{(['snapshots','review','recovered'] as Section[]).filter(section=>detail.page_state?.cursors[section]).map(section=><button key={section} disabled={!!sectionBusy} onClick={()=>void loadSection(section)}>{section==='snapshots'?t('화면 더 보기'):section==='review'?t('검토 항목 더 보기'):t('복구 기록 더 보기')}</button>)}</div>}
        {sectionBusy&&<p role="status" className="library-loading-row"><LoaderCircle size={16} className="busy-icon" aria-hidden="true"/><span>{t("추가 기록을 불러오는 중입니다.")}</span></p>}{sectionError&&<p role="alert">{sectionError}</p>}
        <section className="detail-secondary-toolbar" tabIndex={-1} aria-label={t("회의 도구")}><h3>{t("정보와 도구")}</h3>
        <MeetingQuestions showLabel sourceEpoch={sourceEpoch} key={`questions:${detail.id}`} meetings={[{id:detail.id,title:detail.title}]} disabled={active||Boolean(busy)||detail.status==="recording"||detail.trashed_at!=null} onBusy={setQuestionBusy} onReference={(source:QuestionSource)=>{if(source.kind==="personal_note")setToolRequest({tab:"memo",sequence:Date.now()});else openReference(source.reference);}}/>
        <details className="detail-tools" ref={detailTools}><summary title={t("회의 정보·메모·화자")} aria-label={t("회의 정보·메모·화자")}><NotebookPen size={20} aria-hidden="true"/><span>{t("정보·메모")}</span><ChevronDown size={16} aria-hidden="true"/></summary><div className="detail-tools-body">
        <MeetingMetadata key={`metadata:${detail.id}`} meeting={detail} disabled={(Boolean(busy)||interactionBusy)||editing||detail.trashed_at!=null} onSaved={receiveDetail} onDirty={setMetadataDirty}/>
        <PreparationAgenda value={detail.prepared_agenda}/>
        <ContextSnapshot value={detail.reference_context}/><PersonalContextSnapshot value={detail.personal_context}/>
        <MeetingTools readOnly={detail.trashed_at!=null} canEnrollVoice={!active&&detail.status!=="recording"&&detail.trashed_at==null&&(detail.recordings?.length??0)>0} onAnnotationsSynced={next=>{setDetail(previous=>previous?.id===detail.id?{...previous,annotations:next}:previous);setSourceEpoch(v=>v+1);}} openRequest={toolRequest} key={`tools:${detail.id}`} scope={{key:detail.id,meetingId:detail.id,persistent:true}} state={detail.annotations??emptyAnnotations()} captions={detail.captions.flatMap(captionParts).map(annotationCaption)} update={annotations.update} disabled={annotations.saving||(Boolean(busy)||interactionBusy)||detail.trashed_at!=null} error={annotations.error} onJump={key=>{const c=detail.captions.find(c=>(c.key??c.id)===key||captionParts(c).some(p=>p.key===key));if(c)openReference(c.id);}}/>
        <OfflineRecovery active={active||detail.status==='recording'} onRecovered={id=>{if(id===detail.id)void request<MeetingDetail>({op:'get',meeting_id:id}).then(receiveDetail).catch(cause=>setDetailError(failure(cause)));}}/>
        </div></details>
        <NotesHistory showLabel key={`versions:${detail.id}`} meeting={detail} disabled={active||(Boolean(busy)||interactionBusy)||editing||detail.status==="recording"||detail.trashed_at!=null} onRestored={next=>{receiveDetail(next);const format=(next as MeetingDetail).notes_format;setNotesStyle(format?.template?`template:${format.template.id}`:"topics");setNotesLanguage(format?.language??"ko");}}/>
        <MeetingExport showLabel key={`export:${detail.id}`} meetingId={detail.id} revisions={`${detail.metadata_revision}:${detail.notes_revision}:${detail.annotations?.revision}`} disabled={Boolean(busy)||interactionBusy||editing||metadataDirty||templateDirty||annotations.saving||detail.status==="recording"||detail.trashed_at!=null}/>
        </section>
        <footer className="library-delete">
          {detail.trashed_at!=null?<><button className="library-primary" disabled={(Boolean(busy)||interactionBusy)} onClick={()=>void trashMeeting(true)}>{t("회의 복원")}</button>{confirmDelete?<div className="library-confirm" role="alert"><p>{t("이 회의와 모든 기록을 영구 삭제할까요? 휴지통에서 복원할 수 없게 됩니다.")}</p><button onClick={()=>setConfirmDelete(false)}>{t("취소")}</button><button className="library-danger" disabled={(Boolean(busy)||interactionBusy)} onClick={deleteMeeting}>{t("이 회의 영구 삭제")}</button></div>:<button className="library-danger" onClick={()=>setConfirmDelete(true)}>{t("영구 삭제")}</button>}</>:<button title={t("휴지통으로 이동")} aria-label={t("휴지통으로 이동")} disabled={(Boolean(busy)||interactionBusy)||editing||annotations.saving||metadataDirty||templateDirty||detail.status==="recording"} onClick={()=>void trashMeeting()}><Trash2 size={20} aria-hidden="true"/><span>{t("휴지통으로 이동")}</span></button>}
        </footer>
      </article></>}
    </div>}
  </section>;
}
