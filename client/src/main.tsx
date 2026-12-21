import {CaptionFlow} from "./CaptionFlow";
import {AudioLevel,createAudioLevels} from "./AudioLevel";
import {DesktopShortcuts} from './DesktopShortcuts';
import {OfflineRecovery} from './OfflineRecovery';
import {MeetingStart} from "./MeetingStart";
import {useSpeakerFeedback} from './useSpeakerFeedback';
import {displayParagraphs,belongsToCaption} from "./captionParts";
import {WindowTools} from "./WindowTools";
import {CaptureDiagnostics} from "./CaptureDiagnostics";
import {SpeakerBadge,speakerTone} from "./SpeakerBadge";
import {LiveSpeakerBadge,liveSpeakerDescription} from "./LiveSpeakerBadge";
import {RecordingToggle} from "./ui/RecordingToggle";
import {useArchiveLease} from "./ArchiveLease";
import {CalendarReminder,CalendarReminderToast} from "./CalendarMeetings";
import {PersonalContextSettings,PersonalContext,emptyPersonalContext} from "./PersonalContext";
import {CommandPalette,type AppCommand} from "./CommandPalette";
import {MeetingWorkbench} from "./MeetingWorkbench";
import {LiveQuestions} from "./LiveQuestions";
import {Select} from "./ui/Select";
import {MeetingSuggestionBanner,MeetingSuggestionSettings,MeetingSuggestionToast} from "./MeetingSuggestions";
import React, {
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { getCurrentWindow } from "@tauri-apps/api/window";
import {
  Keyboard,
  Bell,
  Type,
  PencilLine,
  Save,
  Plus,
  RotateCcw,
  AudioLines,
  FileAudio,
  WifiOff,
  LoaderCircle,
  MoreHorizontal,
  UserRound,
  MessageCircle,
  ListFilter,
  LockKeyhole,
  TriangleAlert,
  ArrowDown,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Globe,
  Languages,
  CalendarDays,
  Archive,
  NotebookPen,
  Mic,
  MicOff,
  Minus,
  Monitor,
  MonitorOff,
  Pause,
  PanelRight,
  Pin,
  Play,
  Search,
  Settings2,
  Square,
  SunMoon,
  Wifi,
  AlignJustify,
  EyeOff,
  Layers,
  X,
} from "lucide-react";
import {
  errors,
  initialTranscript,
  reducer,
  sourceStatus,
  ServerEvent,
  timeline,
} from "./transcript";
import { Anchor, captureAnchor, isNearBottom, restoreAnchor } from "./reading";
import {Preparation,PreparationAgenda,PreparationUse} from "./MeetingPreparations";
import {SpeakingComposer} from "./SpeakingComposer";
import {MeetingContextSettings,ReferenceDocument} from "./MeetingContext";
import {AutoNotesPanel} from "./AutoNotes";
import { MeetingLibrary } from "./MeetingLibrary";
import { WindowPlacement, Placement } from "./WindowPlacement";
import { SnapshotControls } from "./SnapshotControls";
import relay from "./assets/relay.svg";
import "./style.css";
import { ownsDialogFocus, registerFocusModal, dialogTabStops, textScales, useDialogFocus, useTextScale, useTheme, type ThemeMode } from "./accessibility";
import { speakerLabel, captionTime } from "./speakers";
import {annotatedSpeaker,emptyAnnotations,useAnnotationActions,AnnotationScope} from "./annotations";
import {MeetingTools,CaptionAnnotationControls,AnnotationCaption} from "./MeetingTools";
import {LanguageSelection} from './LanguageSelection';
import {languages,normalizeLanguages,type Lang} from './languages';
import {ShortcutsModal} from './components/ShortcutsModal';
import {SettingsDialog} from './components/SettingsDialog';
import {ensureLocaleLoaded, getLocale, useT} from './i18n';
import {
  DEFAULT_SETTINGS as defaults,
  IDLE_SNAPSHOT as idle,
  friendlyModelName,
  type Settings,
  type Snapshot,
} from './types/app';
export function App() {
  const { t, locale, setLocale } = useT();
  useEffect(() => {
    document.title = t("여울 · 실시간 자막");
  }, [locale]);
  const translateDynamic = (text: string): string => {
    if (locale === "ko" || !text) return text;
    const reconnect = /^연결 끊김 · 재연결 중\((\d+)회\)\. 복구 후 새 자막 세션을 시작합니다\.$/.exec(text);
    if (reconnect) return t("연결 끊김 · 재연결 중({count}회). 복구 후 새 자막 세션을 시작합니다.", { count: reconnect[1] });
    const dropped = /^캡처 중지 중 ([\d.]+)초의 미전송 오디오가 누락되었습니다\.$/.exec(text);
    if (dropped) return t("캡처 중지 중 {seconds}초의 미전송 오디오가 누락되었습니다.", { seconds: dropped[1] });
    return t(text);
  };
  const [audioLevels] = useState(createAudioLevels);
  const persistedSettings=useRef<Settings>(defaults);
  const libraryButton=useRef<HTMLButtonElement>(null),libraryReturn=useRef<HTMLElement|null>(null);
  const [calendarRequest,setCalendarRequest]=useState(0);
  const [meetingTitle,setMeetingTitle]=useState('');
  const [meetingEnded,setMeetingEnded]=useState(false);
  const [setupEpoch,setSetupEpoch]=useState(0);
  const dismissedSessions=useRef(new Set<string>()),showingSetup=useRef(false);
  const [selectedPreparation,setSelectedPreparation]=useState<Preparation|null>(null),[activePreparation,setActivePreparation]=useState<PreparationUse|null>(null);
  const [appliedContext,setAppliedContext]=useState<{enabled:boolean;terms:number;resources:number;glossary_revision:number}>();
  const [settings, setSettings] = useState(defaults),
    [snapshot, setSnapshot] = useState(idle),
    [transcript, dispatch] = useReducer(reducer, initialTranscript),
    [showSettings, setShowSettings] = useState(false),
    [showLibrary, setShowLibrary] = useState(()=>{try{const open=sessionStorage.getItem("yeoul-open-library")==="1";sessionStorage.removeItem("yeoul-open-library");return open;}catch{return false;}}),
    [libraryMeeting, setLibraryMeeting] = useState<string | undefined>(),
    [placement, setPlacement] = useState<Placement>({ anchor: "right", configured: false }),
    [placementLoaded, setPlacementLoaded] = useState(false),
    [showPlacement, setShowPlacement] = useState(false),
    [hasToken, setHasToken] = useState(false),
    [token, setToken] = useState(""),
    [error, setError] = useState(""),
    [captureError, setCaptureError] = useState(false),
    [search, setSearch] = useState(""),
    [searchOpen, setSearchOpen] = useState(false),
    [searchIndex, setSearchIndex] = useState(0),
    [pinned, setPinned] = useState(true),
    [following, setFollowing] = useState(true),
    [saved, setSaved] = useState(false),
    [toastMessage, setToastMessage] = useState(""),
    [elapsedSeconds, setElapsedSeconds] = useState(0);
  const searchInput = useRef<HTMLInputElement>(null);
  const timerSession = useRef<string | null>(null);
  const toastTimer = useRef<number | null>(null);
  const showToast = (msg: string) => {
    setToastMessage(msg);
    if (toastTimer.current != null) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToastMessage(""), 1800);
  };
  useEffect(() => () => { if (toastTimer.current != null) window.clearTimeout(toastTimer.current); }, []);
  const hasDisplayableCaptions = transcript.paragraphs.some(p => !(p.final && p.status === "no_speech" && !p.sourceText.trim()));
  const [recordingState,setRecordingState]=useState<'enabled'|'saving'|'failed'>('enabled');
  const previousPhase=useRef('idle');
  useEffect(()=>{if(snapshot.phase==='idle'&&previousPhase.current!=='idle'){setMeetingTitle('');setMeetingEnded(true);}else if(!['idle','error'].includes(snapshot.phase))setMeetingEnded(false);previousPhase.current=snapshot.phase;},[snapshot.phase]);
  const [preferenceSaving, setPreferenceSaving] = useState(false);
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [speakerFilter, setSpeakerFilter] = useState("all");
  const [showCommands,setShowCommands]=useState(false),[showShortcuts,setShowShortcuts]=useState(false),[noticeRequest,setNoticeRequest]=useState(0);
  const [settingsTab,setSettingsTab]=useState<"general"|"recording">("general");
  const [recordingHost,setRecordingHost]=useState<HTMLDivElement|null>(null);
  const settingsTabId="preferences";
  const openSettings=(tab:"general"|"recording"="general")=>{setSettingsTab(tab);setShowSettings(true);};
  const [toolRequest,setToolRequest]=useState<{tool:"memo"|"question"|"compose";sequence:number;speakerNumber?:number;speakerScope?:string;returnFocus?:HTMLElement}|undefined>();
  const [filterOpen,setFilterOpen]=useState(false),[captionTools,setCaptionTools]=useState<string|null>(null);
  const [questionStart,setQuestionStart]=useState<{key:string;label:string;sequence:number;scope:string}|undefined>();
  const filterButton=useRef<HTMLButtonElement>(null);
  const [copiedCaption, setCopiedCaption] = useState("");
  const copiedTimer = useRef<number | null>(null);
  useEffect(() => () => { if (copiedTimer.current != null) window.clearTimeout(copiedTimer.current); }, []);
  const [textScale, setTextScale] = useTextScale();
  const [themeMode, setThemeMode] = useTheme();
  const [compactDensity, setCompactDensity] = useState<boolean>(() => {
    try { return localStorage.getItem("yeoul-display-density") === "compact"; } catch { return false; }
  });
  const [hideTranslatedSource, setHideTranslatedSource] = useState<boolean>(() => {
    try { return localStorage.getItem("yeoul-hide-source") === "1"; } catch { return false; }
  });
  const [windowOpacity, setWindowOpacity] = useState<100 | 92 | 85>(() => {
    try {
      const saved = Number(localStorage.getItem("yeoul-window-opacity"));
      return saved === 92 || saved === 85 ? saved : 100;
    } catch { return 100; }
  });
  const [probeState, setProbeState] = useState<{ status: "idle" | "testing" | "ok" | "error"; message: string; models?: string[] }>({ status: "idle", message: "" });
  useEffect(() => {
    try { localStorage.setItem("yeoul-display-density", compactDensity ? "compact" : "comfortable"); } catch {}
  }, [compactDensity]);
  useEffect(() => {
    try { localStorage.setItem("yeoul-hide-source", hideTranslatedSource ? "1" : "0"); } catch {}
  }, [hideTranslatedSource]);
  useEffect(() => {
    try { localStorage.setItem("yeoul-window-opacity", String(windowOpacity)); } catch {}
  }, [windowOpacity]);
  useEffect(() => { setProbeState({ status: "idle", message: "" }); }, [settings.endpoint, token, showSettings]);
  const testServerConnection = async () => {
    if (probeState.status === "testing") return;
    setProbeState({ status: "testing", message: "연결 확인 중…" });
    try {
      const result = await invoke<{ ok?: boolean; latency_ms?: number; loaded_models?: string[]; model_prewarm?: string | { state?: string } | null }>("test_server_connection", {
        endpoint: settings.endpoint,
        token: token.trim() ? token.trim() : null,
      });
      const latency = typeof result?.latency_ms === "number" ? ` · ${result.latency_ms}ms` : "";
      const prewarmState = typeof result?.model_prewarm === "string" ? result.model_prewarm : result?.model_prewarm?.state;
      const prewarm = prewarmState === "running" ? ` · ${t("모델 예열 중")}` : prewarmState === "ready" ? ` · ${t("준비 완료")}` : "";
      const models = Array.isArray(result?.loaded_models) ? result.loaded_models.filter(Boolean).map(friendlyModelName) : [];
      setProbeState({ status: "ok", message: `${t("연결됨")}${latency}${prewarm}`, models });
    } catch (cause) {
      setProbeState({ status: "error", message: String(cause) });
    }
  };
  const background = useRef<HTMLDivElement>(null),
    dialog = useRef<HTMLElement>(null);
  const hasCaptions = useRef(false),startControl=useRef<HTMLButtonElement>(null),endControl=useRef<HTMLButtonElement>(null);
  const reader = useRef<HTMLDivElement>(null),
    searchToggle = useRef<HTMLButtonElement>(null),
    anchor = useRef<Anchor | null>(null),
    follow = useRef(true),
    followLocked = useRef(false),
    scrolled = useRef(false);
  const shortcutActions = useRef({ toggleMic: () => {}, togglePause: () => {} });
  useEffect(()=>{
    const key=(event:KeyboardEvent)=>{
      if(event.defaultPrevented||event.isComposing||event.repeat||event.altKey||!(event.metaKey||event.ctrlKey))return;
      const pressed=event.key.toLowerCase();
      if(event.shiftKey){
        if(document.querySelector('[role="dialog"],dialog[open],.meeting-library'))return;
        if(pressed==="m"){event.preventDefault();shortcutActions.current.toggleMic();return;}
        if(pressed==="p"){event.preventDefault();shortcutActions.current.togglePause();return;}
        return;
      }
      if(pressed==="k"){
        if(document.querySelector('[data-command-palette]')){event.preventDefault();setShowCommands(false);return;}
        if(document.querySelector('[role="dialog"],dialog[open]'))return;
        event.preventDefault();setShowCommands(true);
        return;
      }
      if(pressed==="f"){
        if(document.querySelector('[role="dialog"],dialog[open],.meeting-library'))return;
        if(!document.querySelector('main.window.is-landing')){
          event.preventDefault();
          setSearchOpen(true);
          window.setTimeout(()=>{searchInput.current?.focus();searchInput.current?.select();},0);
        }
        return;
      }
      if(pressed===","){
        if(document.querySelector('[role="dialog"],dialog[open],.meeting-library'))return;
        event.preventDefault();
        openSettings();
        return;
      }
      if(pressed==="l"){
        if(document.querySelector('[role="dialog"],dialog[open],.meeting-library'))return;
        event.preventDefault();
        libraryReturn.current=document.activeElement as HTMLElement;
        setLibraryMeeting(undefined);
        setCalendarRequest(0);
        setShowLibrary(true);
        return;
      }
      if(pressed==="/"){
        if(document.querySelector('.shortcuts-dialog')){event.preventDefault();setShowShortcuts(false);return;}
        if(document.querySelector('[role="dialog"],dialog[open],.meeting-library'))return;
        event.preventDefault();
        setShowShortcuts(true);
      }
    };
    document.addEventListener("keydown",key);return()=>document.removeEventListener("keydown",key);
  },[]);
  useEffect(()=>{
    if(snapshot.phase==="connecting"||snapshot.sessionId&&snapshot.sessionId!==timerSession.current){
      if(snapshot.sessionId)timerSession.current=snapshot.sessionId;
      if(snapshot.phase==="connecting")setElapsedSeconds(0);
    }
    if(snapshot.phase==="idle"){timerSession.current=null;setElapsedSeconds(0);return;}
    if(snapshot.phase!=="live"||snapshot.paused)return;
    const interval=window.setInterval(()=>setElapsedSeconds(value=>value+1),1000);
    return()=>window.clearInterval(interval);
  },[snapshot.phase,snapshot.paused,snapshot.sessionId]);
  const active = !["idle", "error"].includes(snapshot.phase);
  const locked = active || snapshot.phase === "finishing";
  const act = async (fn: () => Promise<unknown>) => {
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(String(e));
    }
  };
  useEffect(()=>{if(!selectedPreparation||showLibrary)return;const timer=window.setTimeout(()=>{const node=document.querySelector<HTMLElement>('.selected-preparation');node?.scrollIntoView?.({block:'center'});node?.focus({preventScroll:true});},0);return()=>window.clearTimeout(timer);},[selectedPreparation?.id,showLibrary]);
  useEffect(() => {
    let alive = true, receivedSnapshot = false;
    const receiveSnapshot = (value: Snapshot) => {
      if(!["idle","error"].includes(value.phase))showingSetup.current=false;
      audioLevels.update(value);
      setSnapshot(value);
      dispatch({type: "capture", sources: value.phase === "live" && !value.paused ? [value.micEnabled && !/^(permission\.|device\.changed|error|capture\.stopped)/.test(value.micStatus) ? "mic" : "", value.systemEnabled && !/^(permission\.|device\.changed|error|capture\.stopped)/.test(value.systemStatus) ? "system" : ""].filter(Boolean) : []});
    };
    const unlisteners: Promise<() => void>[] = [];
    unlisteners.push(
      listen<Snapshot>("client-state", (e) => {
        if (alive) {receivedSnapshot = true; receiveSnapshot(e.payload);if(["connecting","reconnecting"].includes(e.payload.phase)){setAppliedContext(undefined);setActivePreparation(null);}if(e.payload.phase==="idle")setActivePreparation(null);}
      }),
    );
    unlisteners.push(listen<{micLevel:number;systemLevel:number}>("client-meter", e => {
      if (alive) audioLevels.update(e.payload);
    }));
    unlisteners.push(listen("show-calendar",()=>{if(alive){setShowSettings(false);setShowPlacement(false);setLibraryMeeting(undefined);setCalendarRequest(Date.now());setShowLibrary(true);}}));
    unlisteners.push(listen<string>("client-control-error", (e) => { if (alive) setError(e.payload); }));
    unlisteners.push(listen("show-settings", () => { if (alive) { setShowCommands(false);setShowPlacement(false);setSettingsTab("general");setShowSettings(true); } }));
    unlisteners.push(listen("show-library", () => { if (alive) { setShowSettings(false); setShowPlacement(false); libraryReturn.current=libraryButton.current; setLibraryMeeting(undefined); setCalendarRequest(0); setShowLibrary(true); } }));
    unlisteners.push(listen("meeting-suggestion-start", () => { if (alive) { setShowSettings(false); setShowPlacement(false); setShowLibrary(false); suggestionStartHandler.current(); } }));
    unlisteners.push(listen("meeting-suggestion-stop", () => { if (alive) suggestionStopHandler.current(); }));
    unlisteners.push(
      listen<ServerEvent>("server-event", (e) => {
        if (alive && !showingSetup.current && !dismissedSessions.current.has(e.payload.session_id??"")) {
          dispatch({ type: "event", event: e.payload, receivedAt:Date.now(), receivedMonotonic:performance.now() });
          if(e.payload.type==="preparation.error")setError(typeof e.payload.error==="string"?e.payload.error:"선택한 회의 준비를 다시 확인해 주세요.");
          if(e.payload.type==="session.ready"){setActivePreparation(e.payload.prepared_agenda??null);setSelectedPreparation(null);}
          if(e.payload.type==="session.ready"&&e.payload.reference_context)setAppliedContext(e.payload.reference_context);
          if(e.payload.type==="session.ready"&&e.payload.context_glossary_unavailable)setError("용어 사전을 불러오지 못해 제공한 문맥·자료만 참고합니다. 서버 저장 상태를 확인해 주세요.");
          if(e.payload.type==="session.ready")setRecordingState(e.payload.audio_recording===true?"saving":"enabled");
          if(e.payload.type==="recording.error"){setRecordingState("failed");setError(typeof e.payload.error==="string"?e.payload.error:"음성을 저장하지 못했습니다. 자막은 계속 표시됩니다.");}
          if (e.payload.type === "storage.error")
            setError("회의 전사를 저장하지 못했습니다. 서버 디스크 상태를 확인해 주세요. 자막은 계속 표시됩니다.");
        }
      }),
    );
    unlisteners.push(
      listen<{ reason: string; interrupted?: boolean }>("client-gap", (e) => {
        if (alive && !showingSetup.current)
          dispatch({
            type: "gap",
            text: e.payload.reason,
            interrupted: e.payload.interrupted,
          });
      }),
    );
    void invoke<{ settings: Settings; hasToken: boolean; snapshot: Snapshot }>(
      "load_settings",
    )
      .then((v) => {
        if (alive) {
          const loaded={ ...defaults, ...v.settings, ...normalizeLanguages(v.settings) };
          persistedSettings.current=loaded;setSettings(loaded);
          setSettingsLoaded(true);
          setHasToken(v.hasToken);
          if (!receivedSnapshot) receiveSnapshot(v.snapshot);
        }
      })
      .catch((e) => setError(String(e)));
    return () => {
      alive = false;
      unlisteners.forEach((p) => void p.then((f) => f()));
    };
  }, []);
  useEffect(() => {
    let alive = true;
    void invoke<Placement>("load_window_placement").then((value) => {
      if (alive) { setPlacement(value); setShowPlacement(!value.configured); setPlacementLoaded(true); }
    }).catch((error) => { if (alive) { setError(String(error)); setShowPlacement(true); setPlacementLoaded(true); } });
    return () => { alive = false; };
  }, []);
  useLayoutEffect(() => {
    if (placementLoaded) void invoke("show_main_window").catch((error) => setError(String(error)));
  }, [placementLoaded]);
  useLayoutEffect(() => {
    const el = reader.current;
    if (!el) return;
    hasCaptions.current = hasDisplayableCaptions;
    if (follow.current) {
      el.scrollTop = hasCaptions.current ? el.scrollHeight : 0;
    } else restoreAnchor(el, anchor.current);
    // Following needs no paragraph geometry; the transition to reading captures
    // its own anchor before any later translation can change the layout.
    anchor.current = follow.current ? null : captureAnchor(el);
  }, [transcript.paragraphs, transcript.gaps, transcript.annotations, search, speakerFilter]);
  useEffect(() => {
    const el = reader.current;
    if (!el) return;
    const resize = new ResizeObserver(() => {
      if (follow.current)
        el.scrollTop = hasCaptions.current ? el.scrollHeight : 0;
      else restoreAnchor(el, anchor.current);
      anchor.current = follow.current ? null : captureAnchor(el);
    });
    resize.observe(el);
    if (el.firstElementChild) resize.observe(el.firstElementChild);
    return () => resize.disconnect();
  }, []);
  useLayoutEffect(() => {
    if (!showLibrary) return;
    const frame = background.current?.parentElement;
    if (!frame) return;
    const previous = frame.scrollTop;
    frame.scrollTop = 0;
    return () => { frame.scrollTop = previous; queueMicrotask(() => { if (frame.isConnected && !frame.classList.contains("has-library")) frame.scrollTop = previous; }); };
  }, [showLibrary]);
  useLayoutEffect(() => {
    if (!showSettings) return;
    const previous = document.activeElement as HTMLElement | null;
    const surface = background.current;
    const modal = dialog.current;
    if (!modal) return;
    const unregister = registerFocusModal(modal);
    const library = surface?.closest('main')?.querySelector<HTMLElement>('.meeting-library');
    const libraryWasHidden = library?.hidden;
    if (library) library.hidden = true;
    if (surface) surface.inert = true;
    const controls = () => dialogTabStops(modal);
    const initial = controls().find(element => element.matches('details[open] input')) ?? controls()[0] ?? modal;
    initial.focus();
    const key = (e: KeyboardEvent) => {
      if (!ownsDialogFocus(modal)) return;
      if (e.key === "Escape") {
        if (e.isComposing) return;
        e.preventDefault();
        e.stopPropagation();
        setShowSettings(false);
      } else if (e.key === "Tab") {
        const items = controls(),
          first = items[0],
          last = items[items.length - 1];
        if (!first) {
          e.preventDefault();
          modal.focus();
        } else if (
          e.shiftKey &&
          (document.activeElement === first ||
            !modal.contains(document.activeElement))
        ) {
          e.preventDefault();
          last.focus();
        } else if (
          !e.shiftKey &&
          (document.activeElement === last ||
            !modal.contains(document.activeElement))
        ) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    const guard = (e: FocusEvent) => {
      if (ownsDialogFocus(modal) && !modal.contains(e.target as Node)) (controls()[0] ?? modal).focus();
    };
    document.addEventListener("keydown", key, true);
    document.addEventListener("focusin", guard, true);
    return () => {
      document.removeEventListener("keydown", key, true);
      document.removeEventListener("focusin", guard, true);
      unregister();
      if (library?.isConnected) library.hidden = libraryWasHidden ?? false;
      if (surface) surface.inert = Boolean(surface.closest('main')?.querySelector('.meeting-library,.placement-dialog,[aria-label="자막 창 위치"]'));
      previous?.focus();
    };
  }, [showSettings]);
  const scroll = () => {
    const el = reader.current;
    if (!el) return;
    if (scrolled.current) {
      const focusedControl = el.contains(document.activeElement) && document.activeElement !== el;
      follow.current = !followLocked.current && !focusedControl && isNearBottom(el);
      setFollowing(follow.current);
    }
    anchor.current = follow.current ? null : captureAnchor(el);
  };
  const resumeFollowing = () => {
    followLocked.current = false;
    follow.current = true;
    anchor.current = null;
    scrolled.current = false;
    setFollowing(true);
    if (reader.current) {
      reader.current.focus({ preventScroll: true });
      reader.current.scrollTop = reader.current.scrollHeight;
    }
  };
  const closeSearch = () => {
    setSearchOpen(false);
    setSearch("");
    setSearchIndex(0);
    searchToggle.current?.focus();
  };
  const control = (action: string, mic?: boolean, system?: boolean) =>
    act(() => invoke("meeting_control", { action, mic, system }));
  const startRecording = () => {
    void act(async () => {
      if (!hasToken) {
        setShowSettings(true);
        return;
      }
      if (!settingsLoaded || preferenceSaving || (!micEnabled && !systemEnabled)) return;
      await invoke("save_settings", { settings, token: null });
      persistedSettings.current = settings;
      if (selectedPreparation && !settings.saveTranscript) {
        setError("회의 준비를 연결하려면 전사 저장을 켜 주세요.");
        return;
      }
      // Preparing a title or reading a prior meeting must not freeze a new session.
      followLocked.current = false;
      follow.current = true;
      scrolled.current = false;
      setFollowing(true);
      const title = meetingTitle.trim() || selectedPreparation?.title || "";
      if (selectedPreparation) {
        await invoke("start_meeting", {
          preparation: { id: selectedPreparation.id, revision: selectedPreparation.revision },
          meetingTitle: title,
        });
      } else if (title) {
        await invoke("start_meeting", { meetingTitle: title });
      } else {
        await invoke("start_meeting");
      }
    });
  };
  const suggestionStartHandler = useRef<() => void>(() => {});
  const suggestionStopHandler = useRef<() => void>(() => {});
  suggestionStartHandler.current = () => {
    if (!active) startRecording();
  };
  suggestionStopHandler.current = () => {
    if (active && snapshot.phase !== "finishing") void control("stop");
  };
  const save = () =>
    act(async () => {
      await invoke("save_settings", { settings, token: token || null });
      persistedSettings.current=settings;
      if (token) setHasToken(true);
      setToken("");
      setSaved(true);
      showToast("설정 저장됨");
      setTimeout(() => setSaved(false), 1800);
      setShowSettings(false);
    });
  const annotationScope: AnnotationScope | undefined = transcript.annotationScope ? {key:transcript.annotationScope,meetingId:transcript.meetingId,sessionId:transcript.session??undefined,persistent:Boolean(transcript.meetingId)} : undefined;
  const annotationState = transcript.annotations?.[annotationScope?.key??""] ?? emptyAnnotations();
  const [sourceEpoch,setSourceEpoch]=useState(0),[sourceNotice,setSourceNotice]=useState("");
  const savedSessions=transcript.sessionOrder.filter(id=>Boolean(transcript.sessionMeetings?.[id]));
  const archiveLease=useArchiveLease(savedSessions.length>0,savedSessions,(value,changed)=>{
    if(value.retired_session_ids.length){
      setSourceNotice("기한이 지난 전사를 정리했습니다. 작성 중인 내용은 유지됩니다.");
      const focused=document.activeElement?.closest('[data-paragraph]')?.getAttribute('data-paragraph');
      if(displayParagraphs(transcript.paragraphs).some(p=>p.id===focused&&value.retired_session_ids.includes(p.session)))reader.current?.focus({preventScroll:true});
      dispatch({type:"retire_sessions",sessions:value.retired_session_ids});setQuestionStart(undefined);
    }
    if(value.retired_caption_keys?.length){
      const keys=value.retired_caption_keys;
      if(displayParagraphs(transcript.paragraphs).some(p=>p.captionKey&&keys.some(key=>belongsToCaption(p.captionKey!,key))&&document.activeElement?.closest('[data-paragraph]')?.getAttribute('data-paragraph')===p.id))reader.current?.focus({preventScroll:true});
      dispatch({type:"retire_captions",keys});setQuestionStart(undefined);setSourceNotice("삭제된 자막을 반영했습니다.");
    }
    if(changed||value.retired_session_ids.length||value.retired_caption_keys?.length)setSourceEpoch(epoch=>epoch+1);
  },transcript.paragraphs.filter(p=>savedSessions.includes(p.session)&&p.final).flatMap(p=>p.captionKey?[p.captionKey]:[]));
  const annotations = useAnnotationActions(annotationScope,annotationState,next=>{if(annotationScope)dispatch({type:"annotations",scope:annotationScope.key,value:next});});
  const displayed=useMemo(()=>displayParagraphs(transcript.paragraphs),[transcript.paragraphs]);
  const shortcutBookmark=useRef<(session:string)=>void>(()=>{});
  shortcutBookmark.current=session=>{const caption=[...displayed].reverse().find(p=>p.session===session&&p.final&&p.sourceText&&p.captionKey&&p.annotationScope===annotationScope?.key);if(!caption?.captionKey||annotations.saving){setError('중요 표시할 확정 자막이 없거나 앞선 변경을 저장 중입니다.');return;}void annotations.update({type:'bookmark',caption_key:caption.captionKey,enabled:!annotationState.bookmarks.includes(caption.captionKey)}).catch(cause=>setError(String(cause)));};
  useEffect(()=>{const off=listen<string>('shortcut-bookmark',event=>shortcutBookmark.current(event.payload));return()=>{void off.then(f=>f());};},[]);
  const stateFor = (p:(typeof transcript.paragraphs)[number]) => transcript.annotations?.[p.annotationScope??""] ?? emptyAnnotations();
  const speakerViews = new Map<(typeof transcript.paragraphs)[number],ReturnType<typeof annotatedSpeaker>>();
  const shownSpeaker = (p:(typeof transcript.paragraphs)[number]) => {
    let view=speakerViews.get(p);
    if(!view){view=annotatedSpeaker(p.captionKey??`${p.session}:${p.id}`,p.speakerId,p.speakerStatus,stateFor(p),p.parentCaptionKey);speakerViews.set(p,view);}
    return view;
  };
  const annotationCaption = (p:(typeof transcript.paragraphs)[number]):AnnotationCaption => ({key:p.captionKey??p.id,parentKey:p.parentCaptionKey,number:p.speakerId,status:p.speakerStatus,text:p.sourceText,time:captionTime(p.position)});
  const jumpToCaption = (key:string) => {
    setSpeakerFilter("all");setSearch("");follow.current=false;setFollowing(false);
    const p=displayed.find(p=>p.captionKey===key||p.parentCaptionKey===key||Boolean(p.parts?.some(part=>`${p.captionKey}.part.${part.index}`===key)));
    window.setTimeout(()=>{const node=Array.from(reader.current?.querySelectorAll<HTMLElement>('[data-paragraph]')??[]).find(node=>node.dataset.paragraph===p?.id);node?.scrollIntoView({block:"center"});node?.focus();},0);
  };
  const voiceKey = (p: (typeof transcript.paragraphs)[number]) => `${p.annotationScope || p.speakerScope || p.session}:${shownSpeaker(p).id}`;
  const speakerRows=displayed.flatMap(p=>p.parts?.[0]?.translation_scope==='caption' ? p.parts.map(part=>({...p,parts:undefined,captionKey:`${p.captionKey}.part.${part.index}`,parentCaptionKey:p.captionKey,speakerId:part.speaker_id,speakerStatus:part.speaker_status})) : [p]);
  const voices = [...new Map(speakerRows.filter(p => shownSpeaker(p).id).map(p => [voiceKey(p), p])).entries()];
  const speakerNumbers = [...new Set(voices.map(([,p])=>shownSpeaker(p).id).filter((id):id is number=>id!=null))];
  const paragraphs = displayed.filter(
    (p) =>
      (speakerFilter === "all" || voiceKey(p) === speakerFilter || speakerRows.some(row=>row.parentCaptionKey===p.captionKey&&voiceKey(row)===speakerFilter)) && !(p.final && p.status === "no_speech" && !p.sourceText.trim()) && (!search ||
      `${p.sourceText} ${p.translation} ${shownSpeaker(p).label}`
        .toLocaleLowerCase()
        .includes(search.toLocaleLowerCase())),
  );
  useEffect(() => { if (speakerFilter !== "all" && !voices.some(([key]) => key === speakerFilter)) setSpeakerFilter("all"); }, [transcript.session, speakerFilter, voices.map(([key]) => key).join(",")]);
  const saveRecordingOptions = async (patch: Partial<Pick<Settings,"micEnabled"|"systemEnabled"|"saveTranscript"|"saveAudio"|"offlineRecovery"|"autoNotes"|"autoNotesLanguage"|"contextEnabled"|"meetingTopic"|"referenceDocuments">>) => {
    if (locked || preferenceSaving) return false;
    const previous = settings;
    const next = { ...settings, ...patch };
    const persisted = { ...persistedSettings.current, ...patch };
    if ((!next.micEnabled && !next.systemEnabled)||(!persisted.micEnabled&&!persisted.systemEnabled)) { setError("입력을 하나 이상 켜 주세요."); return false; }
    setError("");
    setPreferenceSaving(true); setSettings(next);
    try { await invoke("save_settings", { settings: persisted, token: null });persistedSettings.current=persisted;return true; }
    catch (error) { setSettings(previous); const optionLabel = "micEnabled" in patch||"systemEnabled" in patch ? t("오디오 입력 선택") : "saveTranscript" in patch ? t("전사 저장 선택") : "saveAudio" in patch ? t("음성 저장 선택") : "autoNotes" in patch||"autoNotesLanguage" in patch ? t("자동 정리 설정") : t("회의 문맥 설정"); setError(t("{option}을 기억하지 못했습니다. {cause}", { option: optionLabel, cause: String(error) })); return false; }
    finally { setPreferenceSaving(false); }
  };
  const saveRecordingPreference = (saveTranscript:boolean) => saveRecordingOptions({saveTranscript,...(!saveTranscript&&settings.saveAudio?{saveAudio:false}:{}),...(!saveTranscript&&settings.offlineRecovery?{offlineRecovery:false}:{})});
  useEffect(() => { setSearchIndex(0); }, [search]);
  const activeSearchId = search && paragraphs.length > 0 ? paragraphs[searchIndex % paragraphs.length]?.id : undefined;
  const stepSearch = (delta: number) => {
    if (!search || !paragraphs.length) return;
    const next = (searchIndex + delta + paragraphs.length) % paragraphs.length;
    setSearchIndex(next);
    const targetId = paragraphs[next]?.id;
    follow.current = false;
    setFollowing(false);
    window.setTimeout(() => {
      const node = Array.from(reader.current?.querySelectorAll<HTMLElement>('[data-paragraph]') ?? []).find(el => el.dataset.paragraph === targetId);
      node?.scrollIntoView?.({ block: "center" });
    }, 0);
  };
  const copyAllCaptions = async () => {
    const items = paragraphs.filter(p => p.sourceText.trim());
    if (!items.length) return;
    await act(async () => {
      const text = items.map(p => {
        const body = [p.sourceText, p.translation].filter(Boolean).join("\n");
        return `[${captionTime(p.position)}] ${shownSpeaker(p).label}${body ? `\n${body}` : ""}`;
      }).join("\n\n");
      await invoke("copy_notes", { text });
      showToast("전체 자막 복사됨");
    });
  };
  const copyCaption = async (p: (typeof transcript.paragraphs)[number]) => {
    await act(async () => {
      const body = [p.sourceText, p.translation].filter(Boolean).join("\n");
      await invoke("copy_notes", { text: `[${captionTime(p.position)}] ${shownSpeaker(p).label}${body ? `\n${body}` : ""}` });
      setCopiedCaption(p.id);
      if (copiedTimer.current != null) window.clearTimeout(copiedTimer.current);
      copiedTimer.current = window.setTimeout(() => setCopiedCaption(current => current === p.id ? "" : current), 1800);
    });
  };
  const highlight = (text: string) => {
    if (!search) return text;
    const lower = text.toLocaleLowerCase(),
      q = search.toLocaleLowerCase();
    const parts: React.ReactNode[] = [];
    let from = 0,
      index;
    while ((index = lower.indexOf(q, from)) >= 0) {
      parts.push(
        text.slice(from, index),
        <mark key={index}>{text.slice(index, index + search.length)}</mark>,
      );
      from = index + search.length;
    }
    parts.push(text.slice(from));
    return parts;
  };
  // While idle, the next meeting uses saved input choices rather than the last session snapshot.
  const micEnabled = active ? snapshot.micEnabled : settings.micEnabled;
  const systemEnabled = active ? snapshot.systemEnabled : settings.systemEnabled;
  const inputIssues = active ? ([['mic', '마이크', snapshot.micStatus, micEnabled], ['system', '시스템', snapshot.systemStatus, systemEnabled]] as const)
    .filter(([, , status, enabled]) => enabled && status && !['대기', '꺼짐', '일시 정지', '입력 중'].includes(status) && !status.startsWith('capture.started') && !status.startsWith('permission.pending')) : [];
  const liveMic=useSpeakerFeedback(transcript.liveSpeakers?.mic,transcript.recentSpeakers?.mic,active&&snapshot.phase==='live'&&!snapshot.paused&&micEnabled&&!inputIssues.some(([source])=>source==='mic'));
  const liveSystem=useSpeakerFeedback(transcript.liveSpeakers?.system,transcript.recentSpeakers?.system,active&&snapshot.phase==='live'&&!snapshot.paused&&systemEnabled&&!inputIssues.some(([source])=>source==='system'));
  const inputDescription = (status: string, enabled: boolean) => !enabled ? t('꺼짐') : !active ? t('켜짐 · 시작 전') : sourceStatus(status, enabled);
  const speakingParagraphs = new Set(snapshot.phase === 'live' && !snapshot.paused ? transcript.paragraphs.filter(p => p.session === transcript.session && p.speaking && !p.interrupted && (p.source === 'mic' ? micEnabled : systemEnabled) && (!transcript.liveSpeakers?.[p.source] || (p.source === 'mic' ? liveMic : liveSystem)?.active)).map(p => p.id) : []);
  const rawSessionMessage = snapshot.phase === 'paused' ? '일시 정지' : snapshot.phase === 'live' && ['실시간 자막', '실시간 자막 · 음성이 들어오면 표시됩니다.'].includes(snapshot.message) ? '실시간 자막' : snapshot.message;
  const sessionMessage = translateDynamic(rawSessionMessage);
  const quietSession = !active || snapshot.phase === 'paused' || (snapshot.phase === 'live' && ['실시간 자막','실시간 자막 · 음성이 들어오면 표시됩니다.','모든 입력이 꺼져 있습니다. 입력을 켜 주세요.'].includes(snapshot.message));
  const followControl = (active || hasDisplayableCaptions) ? <button className="follow-toggle" aria-label={t("자동 따라가기")} aria-pressed={following} title={following ? t("최신 자막 따라가기 · 켜짐") : t("읽기 위치 고정 · 눌러서 따라가기")} onClick={()=>{if(!following){resumeFollowing();return;}followLocked.current=true;follow.current=false;scrolled.current=false;setFollowing(false);if(reader.current)anchor.current=captureAnchor(reader.current);}}>{following?<ArrowDown size={20}/>:<LockKeyhole size={20}/>}</button> : null;
  const meetingOnly=annotationScope?undefined:t("회의를 시작한 뒤 사용");
  const inputUnavailable=!settingsLoaded?t("설정을 불러오는 중"):preferenceSaving?t("입력 설정 저장 중"):active&&!['live','paused'].includes(snapshot.phase)?t("연결 준비 후 사용"):undefined;
  const requestTool=(tool:"memo"|"question"|"compose")=>setToolRequest(previous=>({tool,sequence:(previous?.sequence??0)+1}));
  const togglePinned=()=>void act(async()=>{await getCurrentWindow().setAlwaysOnTop(!pinned);setPinned(!pinned);});
  const commands:AppCommand[]=[
    {id:"search",title:t("자막 검색"),keywords:["찾기","search","find","captions"],shortcut:"⌘ F",icon:<Search size={20}/>,disabledReason:hasDisplayableCaptions?undefined:t("자막이 도착한 뒤 사용"),run:()=>setSearchOpen(true)},
    {id:"copy-all",title:t("전체 자막 복사"),keywords:["복사","copy","transcript","all","내보내기"],icon:<Copy size={20}/>,disabledReason:paragraphs.some(p=>p.sourceText.trim())?undefined:t("복사할 자막이 없습니다"),run:()=>void copyAllCaptions()},
    {id:"memo",title:t("메모 열기"),keywords:["note","notes","화자 이름 별칭 수정","중요 북마크"],icon:<PencilLine size={20}/>,disabledReason:meetingOnly,run:()=>requestTool("memo")},
    {id:"question",title:t("회의 중 질문"),keywords:["요약","catch up","ask","question","놓친 내용"],icon:<MessageCircle size={20}/>,disabledReason:meetingOnly,run:()=>requestTool("question")},
    {id:"compose",title:t("발언 번역"),keywords:["말할 내용 준비","compose","translate"],icon:<Languages size={20}/>,run:()=>requestTool("compose")},
    {id:"transcription-mode",title:settings.transcriptionOnly?t("번역 포함 모드로 전환"):t("전사만 모드로 전환"),keywords:["전사만","번역 끄기","번역 켜기","transcription","translate"],icon:<AudioLines size={20}/>,disabledReason:locked?t("회의 중에는 변경 불가"):settings.languages.length<2?t("언어를 2개 이상 선택하면 전환 가능"):undefined,run:()=>{const {transcriptionOnly:_prev,...rest}=settings;setSettings({...rest,...(!settings.transcriptionOnly?{transcriptionOnly:true}:{})});}},
    {id:"latest",title:t("최신 자막으로"),keywords:["follow","latest","스크롤 따라가기"],icon:<ArrowDown size={20}/>,disabledReason:hasDisplayableCaptions?undefined:t("자막이 도착한 뒤 사용"),run:resumeFollowing},
    {id:"library",title:t("회의록 보관함"),keywords:["library","archive","기록 검색 내보내기 백업 회의 준비"],shortcut:"⌘ L",icon:<Archive size={20}/>,run:()=>{libraryReturn.current=document.activeElement as HTMLElement;setLibraryMeeting(undefined);setCalendarRequest(0);setShowLibrary(true);}},
    {id:"calendar",title:t("예정 회의"),keywords:["calendar","upcoming","일정 캘린더 다음 회의"],icon:<CalendarDays size={20}/>,run:()=>{setLibraryMeeting(undefined);setCalendarRequest(Date.now());setShowLibrary(true);}},
    {id:"notice",title:t("참가자 안내 문구"),keywords:["전사 녹음 공유 안내","notice","participants"],icon:<MessageCircle size={20}/>,disabledReason:settingsLoaded?undefined:t("설정을 불러오는 중"),run:()=>{openSettings("recording");setNoticeRequest(value=>value+1);}},
    {id:"recording",title:t("기록 설정"),keywords:["save","recording","전사 저장 화면 자동 캡처 용어 자료 문맥"],icon:<FileAudio size={20}/>,run:()=>openSettings("recording")},
    {id:"mic",title:micEnabled?t("마이크 끄기"):t("마이크 켜기"),keywords:["mic","microphone","mute","음소거"],shortcut:"⇧⌘ M",icon:micEnabled?<MicOff size={20}/>:<Mic size={20}/>,disabledReason:inputUnavailable,run:()=>{if(active)void control("sources",!micEnabled);else void saveRecordingOptions({micEnabled:!micEnabled});}},
    {id:"system",title:systemEnabled?t("시스템 오디오 끄기"):t("시스템 오디오 켜기"),keywords:["system","상대 소리","audio"],icon:systemEnabled?<MonitorOff size={20}/>:<Monitor size={20}/>,disabledReason:inputUnavailable,run:()=>{if(active)void control("sources",undefined,!systemEnabled);else void saveRecordingOptions({systemEnabled:!systemEnabled});}},
    ...(active?[{id:"pause",title:snapshot.paused?t("자막 다시 시작"):t("자막 일시 정지"),keywords:["pause","resume"],shortcut:"⇧⌘ P",icon:snapshot.paused?<Play size={20}/>:<Pause size={20}/>,disabledReason:['live','paused'].includes(snapshot.phase)?undefined:t("연결 준비 후 사용"),run:()=>void control(snapshot.paused?"resume":"pause")},{id:"stop",title:t("회의 종료"),keywords:["stop","end"],icon:<Square size={20}/>,disabledReason:snapshot.phase==="finishing"?t("종료 처리 중"):undefined,run:()=>endControl.current?.click()}]:[{id:"start",title:t("자막 시작"),keywords:["start","녹음"],icon:<Play size={20}/>,disabledReason:!settingsLoaded?t("설정을 불러오는 중"):preferenceSaving?t("입력 설정 저장 중"):!micEnabled&&!systemEnabled?t("입력을 하나 이상 켜 주세요"):selectedPreparation&&!settings.saveTranscript?t("준비를 연결하려면 전사 저장 필요"):undefined,run:()=>startControl.current?.click()}]),
    {id:"placement",title:t("창 위치 변경"),keywords:["window","position","placement","오른쪽 왼쪽 위 아래"],icon:<PanelRight size={20}/>,run:()=>setShowPlacement(true)},
    {id:"pin",title:pinned?t("항상 위에 해제"):t("항상 위에 고정"),keywords:["pin","top","고정"],icon:<Pin size={20}/>,run:togglePinned},
    {id:"larger",title:t("글자 크게"),keywords:["font","text","increase","확대"],shortcut:"⌘ +",icon:<Plus size={20}/>,disabledReason:textScale===200?t("최대 200%"):undefined,run:()=>setTextScale(textScales[Math.min(textScales.length-1,textScales.indexOf(textScale as typeof textScales[number])+1)])},
    {id:"smaller",title:t("글자 작게"),keywords:["font","text","decrease","축소"],shortcut:"⌘ −",icon:<Minus size={20}/>,disabledReason:textScale===100?t("기본 100%"):undefined,run:()=>setTextScale(textScales[Math.max(0,textScales.indexOf(textScale as typeof textScales[number])-1)])},
    {id:"reset-size",title:t("기본 글자 크기"),keywords:["font","reset","100%"],shortcut:"⌘ 0",icon:<RotateCcw size={20}/>,run:()=>setTextScale(100)},
    {id:"theme",title:t("화면 테마 전환 ({next})",{next:themeMode==="dark"?t("라이트"):themeMode==="light"?t("시스템"):t("다크")}),keywords:["theme","appearance","dark","light","다크","라이트","밝은","어두운"],icon:<SunMoon size={20}/>,run:()=>setThemeMode(themeMode==="dark"?"light":themeMode==="light"?"system":"dark")},
    {id:"ui-locale",title:t("화면 언어 전환 (한국어 / English)"),keywords:["language","locale","interface","korean","english","화면 언어","한국어","영어"],icon:<Globe size={20}/>,run:()=>setLocale(locale==="ko"?"en":"ko")},
    {id:"density",title:compactDensity?t("자막 간격 기본으로"):t("자막 간격 좁게"),keywords:["compact","density","spacing","간격","밀도","컴팩트"],icon:<AlignJustify size={20}/>,run:()=>setCompactDensity(value=>!value)},
    {id:"hide-source",title:hideTranslatedSource?t("원문 함께 표시"):t("번역 있을 때 원문 숨기기"),keywords:["번역만","원문 숨김","source","translation"],icon:<EyeOff size={20}/>,run:()=>setHideTranslatedSource(value=>!value)},
    {id:"opacity",title:t("창 투명도 전환 ({next})",{next:windowOpacity===100?"92%":windowOpacity===92?"85%":"100%"}),keywords:["opacity","투명","반투명","배경"],icon:<Layers size={20}/>,run:()=>setWindowOpacity(value=>value===100?92:value===92?85:100)},
    {id:"shortcuts",title:t("키보드 단축키 보기"),keywords:["shortcut","hotkey","키보드","단축키","도움말"],shortcut:"⌘ /",icon:<Keyboard size={20}/>,run:()=>setShowShortcuts(true)},
    {id:"settings",title:t("서버 및 입력 설정"),keywords:["settings","preferences","권한 연결 토큰 언어"],shortcut:"⌘ ,",icon:<Settings2 size={20}/>,run:()=>openSettings()},
  ];
  shortcutActions.current = {
    toggleMic: () => {
      if (inputUnavailable) return;
      if (active) void control("sources", !micEnabled);
      else void saveRecordingOptions({ micEnabled: !micEnabled });
    },
    togglePause: () => {
      if (!active || !["live", "paused"].includes(snapshot.phase)) return;
      void control(snapshot.paused ? "resume" : "pause");
    },
  };
  const landing = !active && !meetingEnded && !hasDisplayableCaptions;
  const returnToSetup = () => {
    if (active || annotations.saving) return;
    for (const session of transcript.sessionOrder) dismissedSessions.current.add(session);
    if (snapshot.sessionId) dismissedSessions.current.add(snapshot.sessionId);
    showingSetup.current=true;
    dispatch({type:"clear"});
    setMeetingEnded(false);setMeetingTitle('');setSelectedPreparation(null);setActivePreparation(null);setAppliedContext(undefined);
    setSearch('');setSearchOpen(false);setSpeakerFilter('all');setFilterOpen(false);setCaptionTools(null);setQuestionStart(undefined);setToolRequest(undefined);
    setCopiedCaption('');setError('');setSourceNotice('');
    anchor.current=null;followLocked.current=false;follow.current=true;scrolled.current=false;setFollowing(true);
    setSetupEpoch(value=>value+1);
  };
  useEffect(()=>{
    if(!setupEpoch||!landing)return;
    const timer=window.setTimeout(()=>background.current?.querySelector<HTMLInputElement>('.meeting-start-title input')?.focus({preventScroll:true}),0);
    return()=>window.clearTimeout(timer);
  },[setupEpoch,landing]);
  const languageControl = <LanguageSelection value={settings} disabled={locked||!settingsLoaded||preferenceSaving} onChange={choice=>{const {transcriptionOnly: _ignored, ...rest} = settings; setSettings({...rest,...choice,micLanguage:choice.languages.includes(settings.micLanguage)?settings.micLanguage:choice.languages[0],systemLanguage:choice.languages.includes(settings.systemLanguage)?settings.systemLanguage:choice.languages[0]});}}/>;
  const dragWindow = (event:React.MouseEvent<HTMLElement>) => {
    if(event.button!==0 || event.detail>1 || (event.target as HTMLElement).closest('.window-actions,button,input,textarea,select,a,summary,[role="button"]'))return;
    event.preventDefault();
    void act(()=>getCurrentWindow().startDragging());
  };
  const sessionBadgeLabel = snapshot.phase === "paused" ? t("일시 정지") : snapshot.phase === "connecting" ? t("연결 중") : snapshot.phase === "reconnecting" ? t("재연결 중") : snapshot.phase === "loading" ? t("준비 중") : snapshot.phase === "finishing" ? t("마무리 중") : t("실시간");
  const formatElapsed = (total: number) => {
    const hrs = Math.floor(total / 3600), mins = Math.floor((total % 3600) / 60), secs = total % 60;
    return hrs > 0 ? `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}` : `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  };
  const showElapsed = active && (snapshot.phase === "live" || snapshot.phase === "paused" || elapsedSeconds > 0);
  return (
    <main data-opacity={windowOpacity !== 100 ? String(windowOpacity) : undefined} className={`window ${landing ? "is-landing" : ""} ${snapshot.phase === "live" ? "reading-live" : ""} ${error || captureError || snapshot.phase === "error" ? "has-error" : ""} ${textScale > 100 ? "large-text" : ""} ${showLibrary ? "has-library" : ""} ${compactDensity ? "density-compact" : ""} ${hideTranslatedSource ? "hide-translated-source" : ""}`}>
      <div className="sr-only" role="log" aria-live="polite" aria-relevant="additions" aria-label={t("확정 자막 알림")}>
        {paragraphs.filter(p => p.final && p.sourceText.trim()).slice(-3).map(p => <div key={p.id}>{shownSpeaker(p).label + ": "}<span lang={p.language || (p.source === "mic" ? settings.micLanguage : settings.systemLanguage)}>{p.sourceText}</span>{" "}<span lang={p.targetLanguage || settings.languages.find(language => language !== (p.language || (p.source === "mic" ? settings.micLanguage : settings.systemLanguage)))}>{p.translation}</span></div>)}
      </div>
      <div
        ref={background}
        className="meeting-surface"
        inert={showSettings || showLibrary || showPlacement}
        aria-hidden={showSettings || showLibrary || showPlacement ? true : undefined}
      >
        <header className="topbar" onMouseDown={dragWindow} title={t("상단을 드래그해 창 이동")}>
          <div className="brand">
            <img className="brand-mark" src={relay} alt="" />
            <span className="brand-name">{t("여울")}</span>
            {active&&<span className={`session-indicator ${snapshot.phase}`} title={sessionMessage} role="img" aria-label={sessionMessage}>{snapshot.phase==="paused"?<Pause size={14} aria-hidden="true"/>:["connecting","loading","finishing"].includes(snapshot.phase)?<LoaderCircle size={14} className="busy-icon" aria-hidden="true"/>:<span className="status-dot" aria-hidden="true"/>}<span className="session-indicator-text" aria-hidden="true">{sessionBadgeLabel}</span>{showElapsed&&<span className="session-elapsed" aria-hidden="true">{formatElapsed(elapsedSeconds)}</span>}</span>}
          </div>
          <span className="window-drag-space" aria-hidden="true"/>
          <div className="window-actions secondary-chrome">
            <button ref={libraryButton} title={snapshot.endedMeetingId&&!active?t("방금 회의 기록 · 보관함 (⌘L)"):t("회의록 보관함 · ⌘L")} aria-label={t("회의록 보관함")} aria-keyshortcuts="Meta+L Control+L" onClick={event => { libraryReturn.current=event.currentTarget; event.currentTarget.focus(); setLibraryMeeting(snapshot.endedMeetingId&&!active?snapshot.endedMeetingId:undefined); setCalendarRequest(0); setShowLibrary(true); }}>
              <Archive size={20} />
            </button>
            <WindowTools pinned={pinned} onPlacement={()=>setShowPlacement(true)}
              onPin={togglePinned}
              onMinimize={()=>void act(()=>getCurrentWindow().minimize())}/>
            <button
              title={active?t("창 숨기기 · 회의와 캡처는 계속됩니다"):t("창 숨기기")}
              aria-label={active?t("창 숨기기 · 회의와 캡처 유지"):t("창 숨기기")}
              onClick={() => void act(() => invoke("hide_main_window"))}
            >
              <X size={16} />
            </button>
          </div>
        </header>
        {!landing&&<div className="language-bar secondary-chrome">
          {languageControl}
          <span className="drag-fill" data-tauri-drag-region />
          <div className="language-actions"><button
            ref={searchToggle}
            aria-label={t("자막 검색")}
            aria-expanded={searchOpen}
            title={t("자막 검색")}
            className={searchOpen ? "selected" : ""}
            onClick={() => {
              setSearchOpen(!searchOpen);
              setSearch("");
            }}
          >
            <Search size={17} />
          </button>
          {(active||hasDisplayableCaptions)&&<button ref={filterButton} title={t("화자 필터")} aria-label={t("화자 필터")} aria-expanded={filterOpen} className={speakerFilter!=="all"?"selected":""} onClick={()=>setFilterOpen(value=>!value)}><ListFilter size={20}/></button>}</div>
        </div>}
        {searchOpen && (
          <div className="searchbar" role="search" aria-label={t("자막 검색")} onKeyDown={event => {
            if (event.key === "Escape" && !event.nativeEvent.isComposing) { event.preventDefault(); closeSearch(); }
          }}>
            <Search size={15} />
            <input
              ref={searchInput}
              autoFocus
              placeholder={t("자막 검색")}
              aria-label={t("이 창의 자막 검색")}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => {
                if (!e.nativeEvent.isComposing && e.key === "Enter" && search && paragraphs.length > 0) {
                  e.preventDefault();
                  stepSearch(e.shiftKey ? -1 : 1);
                }
              }}
            />
            {search && (
              <button
                type="button"
                className="searchbar-clear"
                aria-label={t("검색어 지우기")}
                title={t("검색어 지우기")}
                onClick={() => {
                  setSearch("");
                  searchInput.current?.focus();
                }}
              >
                <X size={13} aria-hidden="true" />
              </button>
            )}
            <span role="status" aria-atomic="true" aria-label={t("검색 결과 {count}개", { count: paragraphs.length })}>{search && paragraphs.length > 0 ? t("{current} / {total}개", { current: (searchIndex % paragraphs.length) + 1, total: paragraphs.length }) : t("{count}개", { count: paragraphs.length })}</span>
            {search && paragraphs.length > 1 && (
              <div className="searchbar-nav" role="group" aria-label={t("검색 결과 이동")}>
                <button type="button" aria-label={t("이전 검색 결과")} title={t("이전 결과 · Shift+Enter")} onClick={() => stepSearch(-1)}><ChevronUp size={15} aria-hidden="true" /></button>
                <button type="button" aria-label={t("다음 검색 결과")} title={t("다음 결과 · Enter")} onClick={() => stepSearch(1)}><ChevronDown size={15} aria-hidden="true" /></button>
              </div>
            )}
            <button
              aria-label={t("검색 닫기")}
              onClick={closeSearch}
            >
              <X size={14} />
            </button>
          </div>
        )}
        <span className="sr-only" role="status">{active?sessionMessage:""}</span>
        {active&&!quietSession&&!["connecting","loading","finishing"].includes(snapshot.phase)&&<div className={`status ${snapshot.phase}`} role="status"><LoaderCircle size={16} className="busy-icon" aria-hidden="true"/>{["connecting","reconnecting","loading","finishing"].includes(snapshot.phase)?t(({connecting:"연결 중",reconnecting:"재연결 중",loading:"모델 준비 중",finishing:"마무리 중"} as Record<string,string>)[snapshot.phase]):sessionMessage}</div>}
        <span className="sr-only" role="status">{saved ? t("설정 저장됨") : ""}</span>
        {(toastMessage || saved) && <div className="saved-toast" aria-hidden="true"><Check size={14} /><span>{t(toastMessage || "설정 저장됨")}</span></div>}
        <CalendarReminder active={active} onOpen={()=>{setLibraryMeeting(undefined);setCalendarRequest(Date.now());setShowLibrary(true);}}/>
        <MeetingSuggestionBanner active={active} onStartRecording={startRecording} onStopRecording={()=>{if(active&&snapshot.phase!=="finishing")void control("stop");}} onControlFocus={kind=>{const target=kind==="start"?startControl.current:endControl.current;target?.scrollIntoView?.({block:"center"});target?.focus({preventScroll:true});}}/>
        {(error || snapshot.phase === "error") && (
          <div className="error-banner" role="alert">
            <span>{translateDynamic(error || snapshot.message)}</span>
            <div className="error-banner-actions">
              <button onClick={(event) => { event.currentTarget.focus(); openSettings(); }}>{t("설정 열기")}</button>
              {error && snapshot.phase !== "error" && <button type="button" className="error-banner-dismiss" aria-label={t("오류 닫기")} title={t("닫기")} onClick={() => setError("")}><X size={15} aria-hidden="true" /></button>}
            </div>
          </div>
        )}
        {filterOpen && <div className="speaker-filter" onKeyDown={event=>{if(event.key==="Escape"&&!event.nativeEvent.isComposing){event.preventDefault();setFilterOpen(false);filterButton.current?.focus();}}}><ListFilter size={20} aria-hidden="true"/><label className="sr-only" htmlFor="speaker-filter">{t("화자")}</label><Select id="speaker-filter" aria-describedby="speaker-estimate-help" value={speakerFilter} onChange={event => setSpeakerFilter(event.target.value)}><option value="all">{voices.length > 0 ? t("모두 ({count})", { count: voices.length }) : t("모두")}</option>{voices.map(([key, p]) => <option key={key} value={key}>{shownSpeaker(p).label}{transcript.sessionOrder.length > 1 && p.speakerScope !== voices[0][1].speakerScope ? ` · ${t("다른 연결")}` : ""}</option>)}</Select><span className="sr-only" id="speaker-estimate-help">{t("화자 번호는 목소리를 바탕으로 추정합니다.")}</span></div>}
        {!filterOpen && speakerFilter !== "all" && (() => {
          const matched = voices.find(([key]) => key === speakerFilter);
          return matched ? <div className="active-filter-bar"><span className="active-filter-chip"><ListFilter size={13} aria-hidden="true" /><span>{t("화자 필터: {speaker}", { speaker: shownSpeaker(matched[1]).label })}</span><button type="button" aria-label={t("화자 필터 해제")} title={t("화자 필터 해제")} onClick={() => setSpeakerFilter("all")}><X size={13} aria-hidden="true" /></button></span></div> : null;
        })()}
        <div
          className="reader"
          ref={reader}
          onScroll={scroll}
          onWheel={() => (scrolled.current = true)}
          onTouchStart={() => (scrolled.current = true)}
          onPointerDown={() => { if(!landing)scrolled.current = true; }}
          onKeyDown={(event) => {
            if (!landing && !event.metaKey && !event.ctrlKey && !event.altKey &&
              ["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key))
              scrolled.current = true;
          }}
          onFocusCapture={(event) => {
            if (landing || event.target === event.currentTarget) return;
            follow.current = false;
            scrolled.current = false;
            setFollowing(false);
            anchor.current = captureAnchor(event.currentTarget);
          }}
          tabIndex={0}
          role="region"
          aria-label={t("회의 자막")}
        >
          <div className="transcript-content">
            {!hasDisplayableCaptions ? (
              landing ? <MeetingStart title={meetingTitle} placeholder={selectedPreparation?.title} disabled={!settingsLoaded||preferenceSaving} connected={hasToken} onTitle={setMeetingTitle} onSetup={()=>setShowSettings(true)} onStart={()=>startControl.current?.click()} languages={languageControl}/> : (
              <div className={active?"empty listening-empty":"empty"}>
                {(!hasToken||active)&&<div className="empty-icon">{active?<AudioLines size={24} aria-hidden="true"/>:<Languages size={24} aria-hidden="true"/>}</div>}
                <h1 className={hasToken?"sr-only":undefined}>{active ? t("듣는 중") : t("실시간 번역 자막")}</h1>
                {active&&hasToken&&<p className="listening-hint" aria-hidden="true">{snapshot.phase==="paused"?t("일시 정지됨 · 다시 시작하면 자막이 이어집니다."):settings.languages.length===1||settings.transcriptionOnly?t("음성이 들어오면 원문 전사가 여기에 표시됩니다."):t("음성이 들어오면 실시간 자막이 여기에 표시됩니다.")}</p>}
                {!hasToken&&!active&&<button className="primary" onClick={event=>{event.currentTarget.focus();setShowSettings(true);}}><Settings2 size={16}/>{t("서버 설정")}</button>}

              </div>
              )
            ) : paragraphs.length === 0 ? (
              <div className="no-results-box">
                <p className="no-results">{t("일치하는 자막이 없습니다.")}</p>
                {(search || speakerFilter !== "all") && (
                  <button type="button" className="no-results-reset" onClick={() => { setSearch(""); setSearchOpen(false); setSpeakerFilter("all"); setFilterOpen(false); }}>
                    {t("검색·필터 해제")}
                  </button>
                )}
              </div>
            ) : null}
            {timeline({...transcript,paragraphs:displayed},new Set(paragraphs))
              .map((item, index, items) =>
                item.kind === "notice" ? (
                  <div
                    className="gap"
                    data-notice={item.notice.id}
                    key={`notice-${item.notice.id}`}
                  >
                    ··· {translateDynamic(item.notice.text)}
                  </div>
                ) : (
                  ((p) => {
                    const previous=items[index-1];
                    const prior=previous?.kind==="paragraph"?previous.paragraph:null;
                    const speaker=shownSpeaker(p);
                    const continued=Boolean(p.final&&prior&&prior.final&&!prior.interrupted&&!p.interrupted&&speaker.id!=null&&shownSpeaker(prior).id===speaker.id&&prior.source===p.source&&prior.speakerScope===p.speakerScope&&prior.annotationScope===p.annotationScope&&prior.language===p.language&&p.position-prior.position>=0&&p.position-prior.position<=15*16000);
                    return (
                    <article
                      key={p.id}
                      data-paragraph={p.id}
                      data-speaker-tone={p.parts?.[0]?.translation_scope === "caption" ? "unknown" : speakerTone(speaker.id)}
                      data-search-active={activeSearchId === p.id ? "true" : undefined}
                      data-has-translation={!p.transcriptionOnly && Boolean(p.translation.trim()) ? "true" : undefined}
                      tabIndex={-1}
                      className={
                        (p.interrupted ? "paragraph interrupted" : speakingParagraphs.has(p.id) ? "paragraph speaking" : "paragraph")+(continued?" continued":"")+(p.transcriptionOnly?" transcription-only":"")
                      }
                    >
                      <div className="caption-heading">
                        <div className="source-label">
                          {p.parts?.[0]?.translation_scope !== "caption" && <SpeakerBadge speaker={speaker} provisional={p.speakerStatus==="provisional"} onManage={!continued&&speaker.id!=null&&annotationScope&&p.annotationScope===annotationScope.key?opener=>setToolRequest(previous=>({tool:"memo",sequence:(previous?.sequence??0)+1,speakerNumber:speaker.id!,speakerScope:annotationScope.key,returnFocus:opener})):undefined}/>} 
                          <span className="input-origin" role="img" aria-label={p.source==="mic"?t("마이크"):t("시스템 오디오")} title={p.source==="mic"?t("마이크"):t("시스템 오디오")}>{p.source==="mic"?<Mic size={16} aria-hidden="true"/>:<Monitor size={16} aria-hidden="true"/>}</span>
                          <time className="caption-inline-time">{captionTime(p.position)}</time>
                          <span className="utterance-state sr-only" role="img" aria-label={p.interrupted?t("중단됨"):speakingParagraphs.has(p.id)?t("말하는 중"):p.final?t("확정됨"):t("처리 중")} title={p.interrupted?t("중단됨"):speakingParagraphs.has(p.id)?t("말하는 중"):p.final?t("확정됨"):t("처리 중")}>{p.interrupted?<TriangleAlert size={16} aria-hidden="true"/>:speakingParagraphs.has(p.id)?<AudioLines size={16} aria-hidden="true"/>:!p.final?<LoaderCircle className="busy-icon" size={16} aria-hidden="true"/>:null}</span>
                          {shownSpeaker(p).corrected&&<Check size={14} role="img" aria-label={t("화자 수정됨")}/>}
                        </div>
                        <button className="caption-tools-toggle" title={t("자막 도구")} aria-label={t("{time} 자막 도구", { time: captionTime(p.position) })} aria-expanded={captionTools===p.id} aria-controls={`tools-${p.id}`} onKeyDown={event=>{if(event.key==="Escape"){event.preventDefault();event.stopPropagation();setCaptionTools(null);}}} onClick={event=>{event.currentTarget.focus();setCaptionTools(value=>value===p.id?null:p.id);}}><MoreHorizontal size={20} aria-hidden="true"/></button>
                      </div>
                      <div id={`tools-${p.id}`} className="caption-actions-row" hidden={captionTools!==p.id} onKeyDown={event=>{if(event.key==="Escape"){event.preventDefault();event.stopPropagation();setCaptionTools(null);event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(".caption-tools-toggle")?.focus();}}}>
                        <span className="caption-input" role="img" aria-label={p.source==="mic"?t("마이크"):t("시스템 오디오")} title={p.source==="mic"?t("마이크"):t("시스템 오디오")}>{p.source==="mic"?<Mic size={16} aria-hidden="true"/>:<Monitor size={16} aria-hidden="true"/>}</span><time className="caption-time">{captionTime(p.position)}</time>{p.sourceText&&<button className="caption-copy" data-copied={copiedCaption===p.id?"true":undefined} aria-label={copiedCaption===p.id?t("자막 복사됨"):t("자막 복사")} onClick={()=>void copyCaption(p)}>{copiedCaption===p.id?<Check size={16}/>:<Copy size={16}/>}<span className="sr-only">{t("복사")}</span></button>}
                        {active&&p.final&&p.sourceText&&p.captionKey&&p.annotationScope===transcript.annotationScope&&<button title={t("여기부터 질문")} aria-label={t("{time} 자막부터 질문", { time: captionTime(p.position) })} onClick={()=>{setQuestionStart(previous=>({key:p.captionKey!,label:captionTime(p.position)+" · "+shownSpeaker(p).label,sequence:(previous?.sequence??0)+1,scope:transcript.annotationScope!}));setToolRequest(previous=>({tool:"question",sequence:(previous?.sequence??0)+1}));setCaptionTools(null);}}><MessageCircle size={16} aria-hidden="true"/></button>}
                        {p.parts?.[0]?.translation_scope!=="caption"&&annotationScope&&p.annotationScope===annotationScope.key&&<CaptionAnnotationControls caption={annotationCaption(p)} state={annotationState} numbers={speakerNumbers} update={annotations.update} disabled={annotations.saving}/>}
                      </div>
                      {p.parts?.[0]?.translation_scope === "caption" ? <div className="caption-source-spans" lang={p.language || (p.source === "mic" ? settings.micLanguage : settings.systemLanguage)}>{p.parts.map(part=>{
                        const key=`${p.captionKey}.part.${part.index}`;
                        const view=annotatedSpeaker(key,part.speaker_id,part.speaker_status,stateFor(p),p.captionKey);
                        const entry:AnnotationCaption={key,parentKey:p.captionKey,number:part.speaker_id,status:part.speaker_status,text:part.text,time:captionTime(part.start_sample)};
                        return <div className="caption-source-span" data-speaker-tone={speakerTone(view.id)} key={key}><div className="caption-source-span-heading"><SpeakerBadge speaker={view} provisional={part.speaker_status==="provisional"}/>{annotationScope&&p.annotationScope===annotationScope.key&&<CaptionAnnotationControls caption={entry} state={annotationState} numbers={speakerNumbers} update={annotations.update} disabled={annotations.saving}/>}</div><p className="source-text"><CaptionFlow text={part.text} renderText={highlight}/></p></div>;
                      })}</div> : <p className="source-text" lang={p.sourceText ? p.language || (p.source === "mic" ? settings.micLanguage : settings.systemLanguage) : locale}>
                        {(p.sourceText?<CaptionFlow text={p.sourceText} renderText={highlight}/>:null) || <span role="img" aria-label={t("음성을 듣고 있습니다")}><AudioLines size={20} aria-hidden="true"/></span>}
                      </p>}
                      {p.parts?.[0]?.translation_scope==="caption"&&p.parts.length>1&&<span className="shared-translation-label">{t("문장 전체 번역")}</span>}
                      {!p.transcriptionOnly&&<p
                        className={`translation ${!p.translation ? "placeholder" : ""}`}
                        lang={p.translation ? p.targetLanguage || settings.languages.find(language => language !== (p.language || (p.source === "mic" ? settings.micLanguage : settings.systemLanguage))) : locale}
                      >
                        {(p.translation?<CaptionFlow text={p.translation} renderText={highlight}/>:null) || (p.interrupted ? t("연결 중단") : p.final ? (errors[p.status] ? t(errors[p.status]) : <span role="img" title={t("번역 없음")} aria-label={t("번역 없음")}><Minus size={20} aria-hidden="true"/></span>) : <span className="translation-wait" role="status" aria-label={t("번역 중")}><span aria-hidden="true">···</span></span>)}
                      </p>}
                      {p.pending&&p.translation&&<span className="translation-updating" role="status" aria-label={t("번역 갱신 중")}><LoaderCircle size={14} className="busy-icon" aria-hidden="true"/></span>}
                      {p.final&&p.status!=="ok"&&p.translation&&<span className="caption-error">{errors[p.status]?t(errors[p.status]):p.status}</span>}
                    </article>
                  );})(item.paragraph)
                ),
              )}
          </div>
        </div>
        {!following && hasDisplayableCaptions && (
          <button
            className="jump"
            title={t("최신 자막으로")}
            aria-label={t("최신 자막으로")}
            onClick={resumeFollowing}
          >
            <ArrowDown size={16} aria-hidden="true" />
            <span aria-hidden="true">{t("최신 자막으로")}</span>
          </button>
        )}
        {snapshot.endedMeetingId&&!active&&!landing&&<AutoNotesPanel key={snapshot.endedMeetingId} meetingId={snapshot.endedMeetingId} onCompleted={()=>{}}/>}
        {selectedPreparation&&!active&&<section className="selected-preparation" aria-label={t("이번 회의 준비")} tabIndex={-1}><div className="selected-preparation-heading"><strong>{selectedPreparation.title}</strong><button title={t("준비 연결 해제")} aria-label={t("이번 시작에서 준비 제외")} onClick={()=>setSelectedPreparation(null)}><X size={20} aria-hidden="true"/></button></div><PreparationAgenda compact value={{...selectedPreparation,prepared_at:selectedPreparation.updated_at}}/>{!settings.saveTranscript&&<><p>{t("준비를 회의 기록과 연결하려면 전사 저장이 필요합니다.")}</p><button disabled={preferenceSaving} onClick={()=>void saveRecordingOptions({saveTranscript:true})}>{t("전사 저장을 켜고 준비 연결")}</button></>}</section>}
        {active&&<PreparationAgenda value={activePreparation}/>}
        <MeetingWorkbench
          resetKey={setupEpoch}
          openRequest={toolRequest}
          memo={annotationScope?panel=><MeetingTools openRequest={toolRequest?.tool==="memo"&&toolRequest.speakerNumber!=null&&toolRequest.speakerScope===annotationScope.key?{tab:"speakers",sequence:toolRequest.sequence,speakerNumber:toolRequest.speakerNumber}:undefined} panel={panel} scope={annotationScope} state={annotationState} captions={displayed.filter(p=>p.annotationScope===annotationScope.key).map(annotationCaption)} update={annotations.update} disabled={annotations.saving||snapshot.phase==="finishing"} error={annotations.error} onJump={key=>{panel.onClose();requestAnimationFrame(()=>jumpToCaption(key));}}/>:undefined}
          question={transcript.annotationScope?panel=><LiveQuestions evidenceEpoch={sourceEpoch} meetingId={transcript.meetingId} panel={panel} startAt={questionStart?.scope===transcript.annotationScope?questionStart:undefined} key={transcript.annotationScope} sessionId={snapshot.sessionId} available={["live","paused"].includes(snapshot.phase)} captionKeys={displayed.flatMap(p=>[p.captionKey??"",...(p.parts?.[0]?.translation_scope==="caption"?p.parts.map(part=>`${p.captionKey}.part.${part.index}`):[])])} onReference={key=>{panel.onClose();requestAnimationFrame(()=>jumpToCaption(key));}}/>:undefined}
          compose={panel=><SpeakingComposer panel={panel} languages={settings.languages} primary={settings.translationLanguage} fallback={settings.fallbackLanguage} sessionId={active?snapshot.sessionId:null} disabled={!hasToken||["connecting","reconnecting","finishing"].includes(snapshot.phase)}/>}
          error={annotations.error}
          trailing={<>{followControl}
        <SnapshotControls settingsTarget={showSettings&&settingsTab==="recording"?recordingHost:null} onSettingsRequest={()=>openSettings("recording")} context={<MeetingContextSettings compact value={settings} locked={locked} saving={preferenceSaving} onSave={saveRecordingOptions} applied={appliedContext}/>} compact={!landing} audioStatus={active?recordingState:"enabled"} saveAudio={Boolean(settings.saveAudio)} languages={settings.languages} noticeRequest={noticeRequest} saveTranscript={settings.saveTranscript} active={locked} onErrorVisibilityChange={setCaptureError}>
        {error && <p role="alert" className="form-error">{translateDynamic(error)}</p>}
        <div className="recording-preference">
          <span className="sr-only">{settings.saveTranscript?t("집 서버에 저장"):t("저장 안 함 · 이 창에서만 읽기")}</span>
          <RecordingToggle shortLabel={t("전사 저장")} label={t("전사 저장")} checked={settings.saveTranscript} disabled={locked||preferenceSaving} onChange={value=>void saveRecordingPreference(value)}><Save size={20}/></RecordingToggle>
        </div>
        <div className="recording-preference">
          <RecordingToggle shortLabel={t("원본 음성")} label={t("원본 음성 저장")} description={t("녹음 파일을 함께 보관")} checked={Boolean(settings.saveAudio)&&settings.saveTranscript} disabled={locked||preferenceSaving||!settings.saveTranscript} onChange={value=>void saveRecordingOptions({saveAudio:value})}><FileAudio size={20}/></RecordingToggle>
        </div>
        <div className="recording-preference auto-notes-preference">
          <RecordingToggle shortLabel={t("자동 회의록")} label={t("자동 정리")} checked={Boolean(settings.autoNotes)} disabled={locked||preferenceSaving||!settings.saveTranscript} onChange={value=>void saveRecordingOptions({autoNotes:value})}><NotebookPen size={20}/></RecordingToggle>
          {settings.autoNotes&&<label className="recording-language"><span>{t("정리 언어")}</span><Select aria-label={t("자동 정리 언어")} value={settings.autoNotesLanguage??"ko"} disabled={locked||preferenceSaving||!settings.saveTranscript} onChange={event=>void saveRecordingOptions({autoNotesLanguage:event.target.value as "ko"|"en"})}><option value="ko">한국어</option><option value="en">English</option></Select></label>}
        </div>
        <div className="recording-preference">
          <RecordingToggle shortLabel={t("오프라인 복구")} label={t("연결 중단 시 암호화 로컬 음성 복구")} description={t("연결 중단 구간을 임시 보관")} checked={Boolean(settings.offlineRecovery)&&settings.saveTranscript} disabled={locked||preferenceSaving||!settings.saveTranscript} onChange={value=>void saveRecordingOptions({offlineRecovery:value})}><WifiOff size={20}/></RecordingToggle>
        </div>
        </SnapshotControls></>}
        />
        <footer>
          <div className="input-controls secondary-chrome">
            <button
              className={
                micEnabled ? "source-toggle" : "source-toggle off"
              }
              title={`${t("마이크")} · ${inputDescription(snapshot.micStatus, micEnabled)}${liveSpeakerDescription(liveMic,annotationState)?" · "+liveSpeakerDescription(liveMic,annotationState):""}`}
              aria-describedby="mic-state mic-feedback"
              aria-label={t("마이크 전환")}
              aria-pressed={micEnabled}
              disabled={!settingsLoaded || preferenceSaving || (active && snapshot.phase !== "live" && snapshot.phase !== "paused")}
              onClick={() => active ? void control("sources", !micEnabled) : void saveRecordingOptions({micEnabled: !micEnabled})}
            >
              {micEnabled ? <Mic size={17} /> : <MicOff size={17} />}
              {active&&snapshot.phase==="live"&&!snapshot.paused&&micEnabled&&!inputIssues.some(([source])=>source==="mic")&&<LiveSpeakerBadge source="mic" activity={liveMic} annotations={annotationState}/>}
              <span className={landing?"input-choice-label":"sr-only"}>{t("마이크")}</span>
              {inputIssues.some(([source]) => source === "mic") && <TriangleAlert className="input-warning" size={16} aria-hidden="true" />}
              <AudioLevel store={audioLevels} source="mic" active={active && micEnabled && !snapshot.paused}/>
            </button>
            <button
              className={
                systemEnabled ? "source-toggle" : "source-toggle off"
              }
              title={`${t("시스템")} · ${inputDescription(snapshot.systemStatus, systemEnabled)}${liveSpeakerDescription(liveSystem,annotationState)?" · "+liveSpeakerDescription(liveSystem,annotationState):""}`}
              aria-describedby="system-state system-feedback"
              aria-label={t("시스템 오디오 전환")}
              aria-pressed={systemEnabled}
              disabled={!settingsLoaded || preferenceSaving || (active && snapshot.phase !== "live" && snapshot.phase !== "paused")}
              onClick={() =>
                active ? void control("sources", undefined, !systemEnabled) : void saveRecordingOptions({systemEnabled: !systemEnabled})
              }
            >
              {systemEnabled ? (
                <Monitor size={17} />
              ) : (
                <MonitorOff size={17} />
              )}
              {active&&snapshot.phase==="live"&&!snapshot.paused&&systemEnabled&&!inputIssues.some(([source])=>source==="system")&&<LiveSpeakerBadge source="system" activity={liveSystem} annotations={annotationState}/>}
              <span className={landing?"input-choice-label":"sr-only"}>{t("시스템")}</span>
              {inputIssues.some(([source]) => source === "system") && <TriangleAlert className="input-warning" size={16} aria-hidden="true" />}
              <AudioLevel store={audioLevels} source="system" active={active && systemEnabled && !snapshot.paused}/>
            </button>
          </div>
          <div className="main-controls">
            {active ? (
              <>
                <button
                  className="round"
                  aria-label={snapshot.paused ? t("다시 시작") : t("일시 정지")}
                  disabled={snapshot.phase === "finishing"}
                  title={snapshot.paused ? t("다시 시작") : t("일시 정지")}
                  onClick={() =>
                    void control(snapshot.paused ? "resume" : "pause")
                  }
                >
                  {snapshot.paused ? <Play size={17} /> : <Pause size={17} />}
                </button>
                <button
                  className="round stop"
                  aria-label={t("회의 종료")}
                  ref={endControl}
                  title={t("회의 종료")}
                  disabled={snapshot.phase === "finishing"}
                  onClick={() => void control("stop")}
                >
                  <Square size={13} />
                </button>
              </>
            ) : (
              <button
                disabled={!settingsLoaded||preferenceSaving||(!micEnabled&&!systemEnabled)||Boolean(selectedPreparation&&!settings.saveTranscript)}
                ref={startControl}
                className="start"
                title={landing ? t("자막 시작 · ⌘Enter") : t("자막 시작")}
                aria-keyshortcuts={landing ? "Meta+Enter Control+Enter" : undefined}
                onClick={(event) => {
                  event.currentTarget.focus();
                  startRecording();
                }}
              >
                <Play size={13} fill="currentColor" />
                {t("자막 시작")}
              </button>
            )}
            {!active&&!landing&&<button className="finish-meeting" title={t("회의를 마치고 새 회의 준비")} disabled={annotations.saving} onClick={returnToSetup}><Check size={20} aria-hidden="true"/><span>{t("종료")}</span></button>}
            <button
              aria-label={t("설정")}
              title={t("설정")}
              onClick={(event) => { event.currentTarget.focus(); openSettings(); }}
            >
              <Settings2 size={18} />
            </button>
          </div>
        </footer>
        <div className="sr-only" role="status" aria-atomic="true">
          <span id="mic-state">{t("마이크")} · {inputDescription(snapshot.micStatus, micEnabled)} {liveMic?.active?liveSpeakerDescription(liveMic,annotationState):""}</span>
          <span id="system-state">{t("시스템")} · {inputDescription(snapshot.systemStatus, systemEnabled)} {liveSystem?.active?liveSpeakerDescription(liveSystem,annotationState):""}</span>
        </div>
        <span className="sr-only" id="mic-feedback">{liveMic&&'phase' in liveMic?liveSpeakerDescription(liveMic,annotationState):""}</span>
        <span className="sr-only" id="system-feedback">{liveSystem&&'phase' in liveSystem?liveSpeakerDescription(liveSystem,annotationState):""}</span>
        {sourceNotice&&<span className="sr-only" role="status">{t(sourceNotice)}</span>}
        {archiveLease.error&&<div className="error-banner" role="alert">{t(archiveLease.error)}<button onClick={archiveLease.retry}>{t("다시 확인")}</button></div>}
        {inputIssues.length > 0 && <div className="input-notices" role="status">{inputIssues.map(([source, label, status]) => <p key={source}>{t(label)} · {sourceStatus(status, true)}</p>)}</div>}
        {!micEnabled && !systemEnabled && <p className="input-notices" role="status">{t("입력을 하나 이상 켜 주세요.")}</p>}
      </div>
      {showCommands&&<CommandPalette commands={commands} onClose={()=>setShowCommands(false)} onSelect={command=>{setShowCommands(false);window.setTimeout(()=>command.run(),0);}}/>}
      {showShortcuts&&<ShortcutsModal onClose={()=>setShowShortcuts(false)}/>}
      {showPlacement && <WindowPlacement value={placement} onClose={() => setShowPlacement(false)}
        onApply={(value) => { setPlacement(value); setShowPlacement(false); }} />}
      {showLibrary && <MeetingLibrary calendarRequest={calendarRequest} returnFocus={libraryReturn.current??libraryButton.current} onApplyPreparation={value=>{if(!locked){setSelectedPreparation(value);setShowLibrary(false);}}} onAnnotationsChanged={(scope,value)=>dispatch({type:"annotations",scope,value})} initialMeetingId={libraryMeeting} active={locked} onClose={() => setShowLibrary(false)} />}
      {showSettings && (
        <SettingsDialog
          dialogRef={dialog}
          settingsTabId={settingsTabId}
          settingsTab={settingsTab}
          setSettingsTab={setSettingsTab}
          settings={settings}
          setSettings={setSettings}
          locked={locked}
          active={active}
          preferenceSaving={preferenceSaving}
          hasToken={hasToken}
          setHasToken={setHasToken}
          token={token}
          setToken={setToken}
          error={error ? translateDynamic(error) : ""}
          setError={setError}
          probeState={probeState}
          textScale={textScale}
          setTextScale={setTextScale}
          themeMode={themeMode}
          setThemeMode={setThemeMode}
          windowOpacity={windowOpacity}
          setWindowOpacity={setWindowOpacity}
          compactDensity={compactDensity}
          setCompactDensity={setCompactDensity}
          hideTranslatedSource={hideTranslatedSource}
          setHideTranslatedSource={setHideTranslatedSource}
          snapshot={snapshot}
          setRecordingHost={setRecordingHost}
          onSave={save}
          onTestConnection={testServerConnection}
          onAct={act}
          onClose={() => setShowSettings(false)}
          onOpenCommands={() => {
            setShowSettings(false);
            window.setTimeout(() => setShowCommands(true), 0);
          }}
          onRecovered={(id) => {
            setShowSettings(false);
            setLibraryMeeting(id);
            setShowLibrary(true);
          }}
        />
      )}
    </main>
  );
}
const root = document.getElementById("root");
if (root) {
  const mount = () => {
    createRoot(root).render(
      getCurrentWindow().label === "meeting-suggestion" ? (
        <MeetingSuggestionToast />
      ) : getCurrentWindow().label === "calendar-reminder" ? (
        <CalendarReminderToast />
      ) : (
        <App />
      ),
    );
  };
  if (getLocale() === "en") void ensureLocaleLoaded("en").finally(mount);
  else mount();
}
