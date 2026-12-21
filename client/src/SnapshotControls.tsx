import {RecordingToggle} from "./ui/RecordingToggle";
import {ParticipantNotice} from "./ParticipantNotice";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useDialogFocus } from "./accessibility";
import { Camera, LockKeyhole, Save, AppWindow, PanelsTopLeft, Monitor, Pause, Play, X } from "lucide-react";
import { useT } from "./i18n";
export interface ScreenCaptureState { enabled: boolean; mode: "auto" | "selected" | "both"; state: string; message: string; savedCount: number; droppedCount: number; meetingId?: string | null; meetingSuppressed?: boolean; previewRevision?: number }
const initial: ScreenCaptureState = { enabled: false, mode: "both", state: "idle", message: "", savedCount: 0, droppedCount: 0 };
interface Preview { meetingId: string | null; revision: number; thumbnails: { id: string; thumbnailBase64: string }[] }
export function SnapshotControls({ saveTranscript, saveAudio=false, audioStatus="enabled", active, children, context, onErrorVisibilityChange, compact=false, openRequest=0, languages, noticeRequest=0, settingsTarget, onSettingsRequest }: { settingsTarget?:HTMLElement|null; onSettingsRequest?:()=>void; languages?:string[]; noticeRequest?:number; openRequest?:number; compact?:boolean; saveTranscript: boolean; saveAudio?:boolean; audioStatus?:"enabled"|"saving"|"failed"; active: boolean; children?: React.ReactNode; context?:React.ReactNode; onErrorVisibilityChange?: (value: boolean) => void }) {
  const { t } = useT();
  const [stateKnown,setStateKnown]=useState(false),[noticeOpen,setNoticeOpen]=useState(false);
  const [state, setState] = useState(initial), [settings, setSettings] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const embedded=Boolean(onSettingsRequest),requestSettings=useRef(onSettingsRequest);requestSettings.current=onSettingsRequest;
  const visible=embedded?Boolean(settingsTarget):settings;
  useEffect(()=>{if(openRequest>0){if(embedded)requestSettings.current?.();else setSettings(true);}},[openRequest,embedded]);
  const [previewOpen, setPreviewOpen] = useState(false), [preview, setPreview] = useState<Preview | null>(null), [previewError, setPreviewError] = useState("");
  const [subscriptionError, setSubscriptionError] = useState(""), [readError, setReadError] = useState("");
  const settingsOpener = useRef<HTMLButtonElement>(null), previewOpener = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDialogElement>(null);
  const handledNotice=useRef(0);
  useEffect(()=>{if(noticeRequest<=handledNotice.current)return;if(embedded){requestSettings.current?.();if(!settingsTarget)return;}else setSettings(true);handledNotice.current=noticeRequest;setPreviewOpen(false);setNoticeOpen(true);},[noticeRequest,settingsTarget,embedded]);
  useLayoutEffect(()=>{if(embedded&&!settingsTarget)setNoticeOpen(false);},[embedded,settingsTarget]);
  const closeSettings = () => { setSettings(false); setNoticeOpen(false); const target=settingsOpener.current; window.setTimeout(() => { if(target?.isConnected)target.focus(); },0); };
  const closePreview = () => { setPreviewOpen(false); const target=(state.savedCount > 0 ? previewOpener : settingsOpener).current??document.querySelector<HTMLButtonElement>(`button[aria-label="${t("설정")}"]`); window.setTimeout(() => { if(target?.isConnected)target.focus(); },0); };
  useDialogFocus(panel, (!embedded&&settings) || previewOpen, () => { if (previewOpen) closePreview(); else closeSettings(); });
  const actionableError = Boolean(error || subscriptionError || readError || previewError || ["error", "permission", "limit"].includes(state.state));
  useEffect(() => { onErrorVisibilityChange?.(actionableError); }, [actionableError, onErrorVisibilityChange]);
  useEffect(() => () => { onErrorVisibilityChange?.(false); }, [onErrorVisibilityChange]);
  const mounted = useRef(true), revision = useRef(0);
  useEffect(() => {
    mounted.current = true;
    let disposed = false, unlisten: (() => void) | undefined;
    const epoch = revision.current;
    void listen<ScreenCaptureState>("screen-capture-state", (event) => { revision.current++; if (!disposed && event.payload && typeof event.payload.enabled === "boolean") { setState(event.payload); setStateKnown(true); setReadError(""); } }).then((stop) => { if (disposed) stop(); else unlisten = stop; }).catch(() => { if (!disposed) setSubscriptionError("화면 캡처 상태를 구독하지 못했습니다."); });
    void invoke<ScreenCaptureState>("screen_capture_state").then((result) => { if (!disposed && revision.current === epoch && result && typeof result.enabled === "boolean") {setState(result);setStateKnown(true);} }).catch(() => { if (!disposed) setReadError("화면 캡처 상태를 확인하지 못했습니다."); });
    return () => { disposed = true; mounted.current = false; unlisten?.(); };
  }, []);
  useEffect(() => {
    setPreview(null); setPreviewError("");
    if (!state.meetingId) return;
    let cancelled = false;
    void invoke<Preview>("screen_capture_preview").then((value) => {
      if (!cancelled && value?.meetingId === state.meetingId && value.revision === state.previewRevision) setPreview(value);
    }).catch(() => { if (!cancelled) setPreviewError("저장된 화면 미리보기를 불러오지 못했습니다."); });
    return () => { cancelled = true; };
  }, [previewOpen, state.meetingId, state.previewRevision]);
  async function command(name: string, args?: Record<string, unknown>) {
    if (busy) return;
    setBusy(true); setError("");
    const epoch = revision.current;
    try {
      const result = await invoke<ScreenCaptureState>(name, args);
      if (mounted.current && revision.current === epoch && result && typeof result.enabled === "boolean") { revision.current++; setState(result); setStateKnown(true); }
    } catch (cause) { if (mounted.current) setError(typeof cause === "string" ? cause : cause instanceof Error ? cause.message : t("화면 캡처 설정을 바꾸지 못했습니다.")); }
    finally { if (mounted.current) setBusy(false); }
  }
  const portalHost = settingsOpener.current?.closest(".window") ?? document.body;
  const rawControlError = error || subscriptionError || readError || (!previewOpen && previewError) || (["error", "permission", "limit"].includes(state.state) ? state.message : "");
  const controlError = rawControlError ? t(rawControlError) : "";
  const currentPreview = preview?.meetingId === state.meetingId && preview?.revision === state.previewRevision ? preview : null;
  const recordingContent=<>
      <div className="recording-settings-body">
      {controlError&&<p role="alert">{controlError}</p>}
      <div className="recording-primary-options" role="group" aria-label={t("저장할 기록")}>
        {children}
        <div className="recording-preference"><RecordingToggle shortLabel={t("화면 자동 캡처")} label={t("공유 화면 자동 캡처")} checked={state.enabled} disabled={busy||(!saveTranscript&&!state.enabled)} onChange={enabled=>{if(!enabled||saveTranscript)void command("screen_capture_configure",{enabled});}}><Camera size={20}/></RecordingToggle></div>
      </div>
      {!saveTranscript&&<p>{t("음성·화면·회의록을 저장하려면 전사 저장을 켜세요.")}</p>}
      {state.enabled&&state.mode!=="auto"&&<p className="own-window-notice">{t("선택한 창은 공유 여부와 관계없이 저장해요.")}</p>}
      {active&&state.meetingId&&state.enabled&&<button disabled={busy} onClick={()=>void command("screen_capture_meeting_off",{suppressed:!state.meetingSuppressed})} title={state.meetingSuppressed?t("이번 회의 캡처 다시 켜기"):t("이번 회의만 캡처 끄기")} aria-label={state.meetingSuppressed?t("이번 회의 캡처 다시 켜기"):t("이번 회의만 캡처 끄기")}>{state.meetingSuppressed?<Play size={20} aria-hidden="true"/>:<Pause size={20} aria-hidden="true"/>}</button>}
      {state.enabled&&<div className="capture-targets" role="group" aria-label={t("화면 캡처 대상")}>{([{mode:"both",label:t("상대 + 내 창"),Icon:PanelsTopLeft},{mode:"auto",label:t("상대 공유"),Icon:Monitor},{mode:"selected",label:t("선택한 창"),Icon:AppWindow}] as const).map(({mode,label,Icon})=><button key={mode} type="button" aria-label={label} title={label} aria-pressed={state.mode===mode} disabled={busy} onClick={()=>void command("screen_capture_configure",{mode})}><Icon size={20} aria-hidden="true"/><span>{label}</span></button>)}</div>}
      {state.enabled&&state.mode!=="auto"&&<button title={state.mode==="both"?t("내 공유 창 선택"):t("공유 창 직접 선택")} aria-label={state.mode==="both"?t("내 공유 창 선택"):t("공유 창 직접 선택")} disabled={busy||!saveTranscript} onClick={()=>void command("screen_capture_pick_window",state.mode==="both"?{combined:true}:undefined)}><AppWindow size={20} aria-hidden="true"/><span>{state.mode==="both"?t("내 공유 창 선택"):t("공유 창 직접 선택")}</span></button>}
      </div>
      <div className="recording-auxiliary-tools" role="group" aria-label={t("기록 보조 설정")}>
        {context}
        {languages&&<ParticipantNotice languages={languages} saveTranscript={saveTranscript} captureEnabled={state.enabled&&!state.meetingSuppressed} saveAudio={saveAudio} open={noticeOpen} onOpenChange={setNoticeOpen} focusRequest={noticeRequest} unavailable={!stateKnown||subscriptionError||readError?t("캡처 상태를 확인한 뒤 안내를 복사할 수 있습니다."):busy?t("설정 반영 후 안내를 복사할 수 있습니다."):undefined}/>}
        <button title={t("캡처 권한 허용")} aria-label={t("캡처 권한 허용")} disabled={busy} onClick={()=>void command("screen_capture_permissions")}><LockKeyhole size={20} aria-hidden="true"/></button>
        <HelpDisclosure label={t("기록 안내")}>
          <p>{t("전사는 집 서버에 저장합니다. 자동 정리는 회의가 끝난 뒤 실행하며, 새 회의 중에는 자막 처리를 우선합니다.")}</p>
          <p>{state.mode==="both"?t("Teams·Slack의 공유 자료를 자동 감지합니다. 내가 공유할 창을 한 번 선택하면 그 창도 내용이 바뀔 때 함께 저장합니다. 내 창을 고르지 않아도 상대 공유 화면 감지는 계속됩니다."):state.mode==="auto"?t("Teams·Slack의 공유 자료 창을 감지합니다. 화면 기록 및 손쉬운 사용 권한이 필요할 수 있습니다."):t("선택 모드에서는 한 번 고른 창의 변경 내용을 기록합니다.")}</p>
          <p>{t("Webex 자동 감지는 실제 앱 검증 전입니다. 감지되지 않으면 캡처할 창을 직접 선택하세요.")}</p>
          <p>{t("자동 캡처는 전사를 저장하는 회의에서만 동작하며 기본값은 꺼짐입니다.")}</p>
        </HelpDisclosure>
      </div>
  </>;
  const closeOnBackdrop = (close: () => void) => (event: React.MouseEvent<HTMLDialogElement>) => {
    if (event.target !== event.currentTarget) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
  };
  return <div className={`snapshot-controls compact${embedded?' embedded-controls':''}`}>
    <div className="snapshot-control-row">
      {(state.savedCount > 0 || previewOpen) && <button ref={previewOpener} className="image-stack" aria-label={t("저장된 화면 {count}장", { count: state.savedCount })} aria-expanded={previewOpen} onClick={event => { event.currentTarget.focus(); if (previewOpen) closePreview(); else { setPreviewOpen(true); setSettings(false); } }}>{currentPreview?.thumbnails.length ? <span className="mini-stack" aria-hidden="true">{currentPreview.thumbnails.map((item) => <img key={item.id} src={`data:image/jpeg;base64,${item.thumbnailBase64}`} alt="" />)}</span> : <Camera size={15} aria-hidden="true" />}<span>{compact?state.savedCount:t("화면 {count}장", { count: state.savedCount })}</span></button>}
      {saveAudio&&saveTranscript&&<span className="audio-recording-indicator" data-status={audioStatus} role="status" title={audioStatus==="failed"?t("원본 음성 저장 중단"):t("원본 음성 저장 켜짐")}><span aria-hidden="true">●</span><span>{audioStatus==="failed"?t("음성 저장 중단"):audioStatus==="saving"?t("음성 저장 중"):t("음성 저장")}</span></span>}
      <span className="sr-only" id="recording-state" role="status">{saveTranscript ? t("전사 저장 켜짐") : t("전사 저장 안 함")} · {t("자동 캡처")} {state.meetingSuppressed ? t("이번 회의 꺼짐") : state.enabled ? t("켜짐") : t("꺼짐")}</span>
      {state.droppedCount > 0 && <span className="capture-dropped" role="status">{t("화면 전송 실패 {count}회", { count: state.droppedCount })}</span>}
      {!embedded&&<button ref={settingsOpener} className="capture-settings-button secondary-chrome" aria-label={t("기록 설정")} aria-describedby="recording-state" title={t("기록 설정 · {transcript} · 자동 캡처 {capture}", { transcript: saveTranscript ? t("전사 저장 켜짐") : t("전사 저장 안 함"), capture: state.enabled && !state.meetingSuppressed ? t("켜짐") : t("꺼짐") })} aria-expanded={settings} onClick={event => { event.currentTarget.focus(); if (settings) closeSettings(); else { setSettings(true); setPreviewOpen(false); } }}><Save size={20} aria-hidden="true"/><span className="sr-only">{t("기록 설정")}</span>{state.enabled && !state.meetingSuppressed && <span className="capture-enabled"><Camera size={14} role="img" aria-label={t("자동 캡처 켜짐")}/></span>}</button>}
    </div>
    {previewOpen && createPortal(<dialog ref={panel} tabIndex={-1} role="dialog" className="live-preview" aria-label={t("저장된 화면 미리보기")} onClick={closeOnBackdrop(closePreview)}><div><strong className="capture-preview-count"><Camera size={20} aria-hidden="true"/><span aria-hidden="true">{state.savedCount}</span><span className="sr-only">{t("저장된 화면 {count}장", { count: state.savedCount })}</span></strong><button aria-label={t("미리보기 닫기")} onClick={closePreview}><X size={14} /></button></div>{previewError || controlError ? <p role="alert">{previewError ? t(previewError) : controlError}</p> : currentPreview?.thumbnails.length ? <div className="live-thumbnails">{currentPreview.thumbnails.map((item) => <img key={item.id} src={`data:image/jpeg;base64,${item.thumbnailBase64}`} alt={t("저장된 화면 {id}", { id: item.id })} />)}</div> : <p>{state.savedCount && state.meetingId ? t("저장된 화면을 불러오는 중…") : t("아직 저장된 화면이 없습니다.")}</p>}<span className="sr-only">{t("서버에 저장된 최근 세 장만 표시합니다.")}</span></dialog>, portalHost)}
    {!visible && !previewOpen && controlError && <p role="alert">{controlError}</p>}
    {embedded&&settingsTarget&&createPortal(<div className="snapshot-settings embedded-recording-settings">{recordingContent}</div>,settingsTarget)}
    {!embedded&&settings && createPortal(<dialog ref={panel} tabIndex={-1} role="dialog" aria-label={t("기록 설정")} className="snapshot-settings" onClick={closeOnBackdrop(closeSettings)}>
      <div className="capture-panel-heading"><strong>{t("기록 설정")}</strong><button aria-label={t("기록 설정 닫기")} onClick={closeSettings}><X size={20}/></button></div>
      {recordingContent}
    </dialog>,portalHost)}
  </div>;
}
