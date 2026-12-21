import React,{useCallback,useEffect,useRef,useState} from "react";
import {invoke} from "@tauri-apps/api/core";
import {Check,ChevronDown,ExternalLink,LoaderCircle,RefreshCw,Stethoscope,TriangleAlert} from "lucide-react";
import {sourceStatus} from "./transcript";
import {dateLocale,useT} from "./i18n";

interface Permissions {
  microphone: "granted"|"notDetermined"|"denied"|"restricted"|"unknown";
  screenRecording: boolean|null;
  accessibility: boolean|null;
}
interface Session {
  phase:string; paused:boolean; micEnabled:boolean; systemEnabled:boolean;
  micStatus:string; systemStatus:string;
}
type Translate=(ko:string,params?:Record<string,string|number>)=>string;
const connectionLabels:Record<string,string>={idle:"연결 전",connecting:"연결 중",reconnecting:"다시 연결 중",loading:"모델 준비 중",live:"연결됨",paused:"일시 정지",finishing:"마무리 중",error:"연결 확인 필요"};
function inputState(session:Session,source:"mic"|"system",t:Translate) {
  if(session.phase==="idle")return t("시작 전");
  if(!(source==="mic"?session.micEnabled:session.systemEnabled))return t("꺼짐");
  if(session.paused||session.phase==="paused")return t("일시 정지");
  if(session.phase!=="live")return t("연결 후 확인");
  const status=source==="mic"?session.micStatus:session.systemStatus;
  if(status.startsWith("capture.started"))return t("캡처 켜짐");
  if(/^(permission\.(denied|pending)|device\.changed|error|audio\.gap)/.test(status))return t(sourceStatus(status,true));
  return ["대기","꺼짐","일시 정지"].includes(status)?t(status):t("미확인");
}
function PermissionRow({label,value,good}:{label:string;value:string;good:boolean}) {
  return <div className="diagnostic-row" data-status={good?"good":"warn"}><dt>{label}</dt><dd>{good?<Check size={16} aria-hidden="true"/>:<TriangleAlert size={16} aria-hidden="true"/>}{value}</dd></div>;
}

/** A manual, read-only check, separate from capture and from connection attempts. */
export function CaptureDiagnostics({session}:{session:Session}) {
  const {t,locale}=useT();
  const [open,setOpen]=useState(false),[permissions,setPermissions]=useState<Permissions|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(""),[checkedAt,setCheckedAt]=useState<number|null>(null);
  const request=useRef(0);
  const check=useCallback(async()=>{
    const revision=++request.current;
    setBusy(true);setPermissions(null);setError("");setCheckedAt(null);
    try {
      const result=await invoke<Permissions>("capture_permissions");
      if(request.current!==revision)return;
      // Older apps/bridges may not expose this command. Missing evidence is unknown.
      if(!result||!["granted","notDetermined","denied","restricted","unknown"].includes(result.microphone)||![true,false,null].includes(result.screenRecording)||![true,false,null].includes(result.accessibility))throw Error("Invalid permission metadata");
      setPermissions(result);setCheckedAt(Date.now());
    } catch {
      if(request.current===revision)setError("권한 상태를 확인하지 못했습니다. 다시 확인해 주세요.");
    } finally {if(request.current===revision)setBusy(false);}
  },[]);
  useEffect(()=>{
    if(open)void check();
    return ()=>{request.current++;};
  },[open,check]);
  const micLabels:Record<Permissions["microphone"],string>={granted:t("허용됨"),notDetermined:t("아직 선택 안 함"),denied:t("허용 필요"),restricted:t("사용 제한됨"),unknown:t("미확인")};
  const preflight=(value:boolean|null)=>value===true?t("허용됨"):value===false?t("설정 확인"):t("미확인");
  const checkedAtText=checkedAt!==null?new Date(checkedAt).toLocaleTimeString(dateLocale(locale),{hour:"2-digit",minute:"2-digit"}):"";
  return <details className="settings-section capture-diagnostics" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary><Stethoscope size={20} aria-hidden="true"/><span>{t("연결·권한 확인")}</span><ChevronDown size={16} className="diagnostic-chevron" aria-hidden="true"/></summary>
    {open&&<div className="diagnostic-content">
      <dl className="diagnostic-session" aria-label={t("현재 연결과 입력")}>
        <div className="diagnostic-row"><dt>{t("서버")}</dt><dd>{t(connectionLabels[session.phase]??"상태 미확인")}</dd></div>
        <div className="diagnostic-row"><dt>{t("마이크")}</dt><dd>{inputState(session,"mic",t)}</dd></div>
        <div className="diagnostic-row"><dt>{t("시스템 오디오")}</dt><dd>{inputState(session,"system",t)}</dd></div>
      </dl>
      <div className="diagnostic-heading"><span>{t("macOS 권한")}{checkedAtText&&<span className="diagnostic-time">{t("{time} 확인",{time:checkedAtText})}</span>}</span>
        <button type="button" title={t("권한 다시 확인")} aria-label={t("권한 다시 확인")} disabled={busy} onClick={()=>void check()}>{busy?<LoaderCircle size={20} className="busy-icon" aria-hidden="true"/>:<RefreshCw size={20} aria-hidden="true"/>}</button>
      </div>
      <p role="status" className="sr-only">{busy?t("권한 확인 중"):permissions?t("권한 확인 완료"):""}</p>
      {permissions&&<dl aria-label={t("권한 조회 결과")}>
        <PermissionRow label={t("마이크")} value={micLabels[permissions.microphone]} good={permissions.microphone==="granted"}/>
        <PermissionRow label={t("화면 기록")} value={preflight(permissions.screenRecording)} good={permissions.screenRecording===true}/>
        <PermissionRow label={t("공유 영역 자동 감지")} value={preflight(permissions.accessibility)} good={permissions.accessibility===true}/>
      </dl>}
      {error&&<p className="form-error" role="alert">{t(error)}</p>}
      <p className="diagnostic-help">{t("시스템 설정 → 개인정보 보호 및 보안에서 확인하세요. 자동 감지에는 손쉬운 사용 권한이 필요합니다. 화면 기록 허용 여부와 실제 시스템 오디오 수신은 다를 수 있습니다.")}</p>
      <button type="button" className="diagnostic-settings" onClick={()=>{
        const revision=request.current;
        void invoke("open_privacy_settings").catch(()=>{if(request.current===revision)setError("시스템 설정을 열지 못했습니다.");});
      }}><ExternalLink size={20} aria-hidden="true"/>{t("시스템 설정")}</button>
      <p className="sr-only">{t("이 확인은 권한을 요청하거나 녹음·서버 연결을 시작하지 않습니다. 실제 수신 여부는 자막을 시작한 뒤 입력 표시에서 확인하세요.")}</p>
    </div>}
  </details>;
}
