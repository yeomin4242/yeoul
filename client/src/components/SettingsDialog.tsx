import React from "react";
import { invoke } from "@tauri-apps/api/core";
import {
  AlignJustify,
  Bell,
  Check,
  EyeOff,
  Globe,
  Keyboard,
  Layers,
  LoaderCircle,
  LockKeyhole,
  Mic,
  MicOff,
  Monitor,
  MonitorOff,
  SunMoon,
  TriangleAlert,
  Type,
  Wifi,
  X,
} from "lucide-react";
import { CaptureDiagnostics } from "../CaptureDiagnostics";
import { DesktopShortcuts } from "../DesktopShortcuts";
import { MeetingSuggestionSettings } from "../MeetingSuggestions";
import { OfflineRecovery } from "../OfflineRecovery";
import { PersonalContextSettings } from "../PersonalContext";
import { textScales, type ThemeMode } from "../accessibility";
import { useT, type UiLocale } from "../i18n";
import { type Settings, type Snapshot } from "../types/app";
import { Select } from "../ui/Select";

export interface ProbeState {
  status: "idle" | "testing" | "ok" | "error";
  message: string;
  models?: string[];
}

export interface SettingsDialogProps {
  dialogRef: React.RefObject<HTMLElement | null>;
  settingsTabId: string;
  settingsTab: "general" | "recording";
  setSettingsTab: (tab: "general" | "recording") => void;
  settings: Settings;
  setSettings: React.Dispatch<React.SetStateAction<Settings>>;
  locked: boolean;
  active: boolean;
  preferenceSaving: boolean;
  hasToken: boolean;
  setHasToken: (value: boolean) => void;
  token: string;
  setToken: (value: string) => void;
  error: string;
  setError: (value: string) => void;
  probeState: ProbeState;
  textScale: number;
  setTextScale: (value: number) => void;
  themeMode: ThemeMode;
  setThemeMode: (mode: ThemeMode) => void;
  windowOpacity: 100 | 92 | 85;
  setWindowOpacity: (value: 100 | 92 | 85) => void;
  compactDensity: boolean;
  setCompactDensity: (value: boolean) => void;
  hideTranslatedSource: boolean;
  setHideTranslatedSource: React.Dispatch<React.SetStateAction<boolean>>;
  snapshot: Snapshot;
  setRecordingHost: (el: HTMLDivElement | null) => void;
  onSave: () => Promise<void>;
  onTestConnection: () => Promise<void>;
  onAct: (fn: () => Promise<void>) => Promise<void>;
  onClose: () => void;
  onOpenCommands: () => void;
  onRecovered: (meetingId: string) => void;
}

export function SettingsDialog({
  dialogRef,
  settingsTabId,
  settingsTab,
  setSettingsTab,
  settings,
  setSettings,
  locked,
  active,
  preferenceSaving,
  hasToken,
  setHasToken,
  token,
  setToken,
  error,
  setError,
  probeState,
  textScale,
  setTextScale,
  themeMode,
  setThemeMode,
  windowOpacity,
  setWindowOpacity,
  compactDensity,
  setCompactDensity,
  hideTranslatedSource,
  setHideTranslatedSource,
  snapshot,
  setRecordingHost,
  onSave,
  onTestConnection,
  onAct,
  onClose,
  onOpenCommands,
  onRecovered,
}: SettingsDialogProps) {
  const { t, locale, setLocale } = useT();
  return (
    <div
      className="modal-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section
        ref={dialogRef}
        tabIndex={-1}
        className="settings preferences-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t("서버 및 입력 설정")}
        onKeyDown={(event) => {
          if (
            (event.metaKey || event.ctrlKey) &&
            event.key.toLowerCase() === "s" &&
            !event.nativeEvent.isComposing
          ) {
            event.preventDefault();
            if (settingsTab === "general" && !locked && !preferenceSaving) void onSave();
          }
        }}
      >
        <div className="modal-heading">
          <div>
            <h2>{t("설정")}</h2>
          </div>
          <button aria-label={t("설정 닫기")} onClick={onClose}>
            <X size={18} />
          </button>
        </div>
        <div className="preferences-tabs" role="tablist" aria-label={t("설정 분류")}>
          {(
            [
              ["general", t("일반")],
              ["recording", t("기록")],
            ] as const
          ).map(([tab, label], index) => (
            <button
              key={tab}
              type="button"
              role="tab"
              id={`${settingsTabId}-${tab}-tab`}
              aria-selected={settingsTab === tab}
              aria-controls={`${settingsTabId}-${tab}-panel`}
              tabIndex={settingsTab === tab ? 0 : -1}
              onClick={() => setSettingsTab(tab)}
              onKeyDown={(event) => {
                if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
                event.preventDefault();
                const next = event.key === "Home" ? 0 : event.key === "End" ? 1 : 1 - index;
                setSettingsTab(next === 0 ? "general" : "recording");
                event.currentTarget.parentElement
                  ?.querySelectorAll<HTMLButtonElement>('[role="tab"]')
                  [next]?.focus();
              }}
            >
              {label}
            </button>
          ))}
        </div>
        {locked && (
          <div className="notice">
            <LockKeyhole size={20} aria-hidden="true" />
            <span>{t("회의 중 연결·언어 고정")}</span>
          </div>
        )}
        <div
          className="settings-content"
          role="tabpanel"
          id={`${settingsTabId}-general-panel`}
          aria-labelledby={`${settingsTabId}-general-tab`}
          hidden={settingsTab !== "general"}
        >
          <section className="settings-primary-options" aria-label={t("입력과 화면")}>
            {(["mic", "system"] as const).map((source) => {
              const enabled = source === "mic" ? settings.micEnabled : settings.systemEnabled;
              return (
                <button
                  key={source}
                  type="button"
                  className="settings-input-toggle"
                  aria-label={source === "mic" ? t("마이크 입력 사용") : t("시스템 오디오 입력 사용")}
                  aria-pressed={enabled}
                  disabled={locked}
                  onClick={() =>
                    setSettings({
                      ...settings,
                      [source === "mic" ? "micEnabled" : "systemEnabled"]: !enabled,
                    })
                  }
                >
                  <span className="settings-row-icon" aria-hidden="true">
                    {source === "mic" ? (
                      enabled ? (
                        <Mic size={20} />
                      ) : (
                        <MicOff size={20} />
                      )
                    ) : enabled ? (
                      <Monitor size={20} />
                    ) : (
                      <MonitorOff size={20} />
                    )}
                  </span>
                  <span className="settings-row-label">
                    {source === "mic" ? t("마이크") : t("시스템 오디오")}
                  </span>
                  <span className="recording-switch" aria-hidden="true">
                    <span className="recording-switch-thumb">{enabled && <Check size={12} />}</span>
                  </span>
                </button>
              );
            })}
            <label className="settings-value-row" htmlFor="text-scale">
              <Type size={20} aria-hidden="true" />
              <span className="settings-row-label">{t("글자 크기")}</span>
              <Select
                id="text-scale"
                value={textScale}
                onChange={(event) => setTextScale(Number(event.target.value))}
              >
                {textScales.map((value) => (
                  <option key={value} value={value}>
                    {value}%
                  </option>
                ))}
              </Select>
            </label>
            <label className="settings-value-row" htmlFor="ui-locale">
              <Globe size={20} aria-hidden="true" />
              <span className="settings-row-label">{t("화면 언어")}</span>
              <Select
                id="ui-locale"
                aria-label={t("화면 언어")}
                value={locale}
                onChange={(e) => setLocale(e.target.value as UiLocale)}
              >
                <option value="ko">한국어</option>
                <option value="en">English</option>
              </Select>
            </label>
            <label className="settings-value-row" htmlFor="theme-mode">
              <SunMoon size={20} aria-hidden="true" />
              <span className="settings-row-label">{t("화면 테마")}</span>
              <Select
                id="theme-mode"
                aria-label={t("화면 테마")}
                value={themeMode}
                onChange={(event) => setThemeMode(event.target.value as ThemeMode)}
              >
                <option value="dark">{t("다크")}</option>
                <option value="light">{t("라이트")}</option>
                <option value="system">{t("시스템 설정")}</option>
              </Select>
            </label>
            <label className="settings-value-row" htmlFor="window-opacity">
              <Layers size={20} aria-hidden="true" />
              <span className="settings-row-label">{t("창 투명도")}</span>
              <Select
                id="window-opacity"
                aria-label={t("창 투명도")}
                value={windowOpacity}
                onChange={(event) => setWindowOpacity(Number(event.target.value) as 100 | 92 | 85)}
              >
                <option value={100}>{t("100% (불투명)")}</option>
                <option value={92}>{t("92% (은은하게)")}</option>
                <option value={85}>{t("85% (반투명)")}</option>
              </Select>
            </label>
            <label className="settings-value-row" htmlFor="caption-density">
              <AlignJustify size={20} aria-hidden="true" />
              <span className="settings-row-label">{t("자막 간격")}</span>
              <Select
                id="caption-density"
                aria-label={t("자막 간격")}
                value={compactDensity ? "compact" : "comfortable"}
                onChange={(event) => setCompactDensity(event.target.value === "compact")}
              >
                <option value="comfortable">{t("기본")}</option>
                <option value="compact">{t("좁게")}</option>
              </Select>
            </label>
            <button
              type="button"
              className="settings-input-toggle"
              aria-label={t("번역 있을 때 원문 숨기기")}
              aria-pressed={hideTranslatedSource}
              onClick={() => setHideTranslatedSource((value) => !value)}
            >
              <span className="settings-row-icon" aria-hidden="true">
                <EyeOff size={20} />
              </span>
              <span className="settings-row-label">{t("번역 있을 때 원문 숨기기")}</span>
              <span className="recording-switch" aria-hidden="true">
                <span className="recording-switch-thumb">
                  {hideTranslatedSource && <Check size={12} />}
                </span>
              </span>
            </button>
          </section>
          <div className="settings-secondary">
            <details className="settings-section server-settings" open={!hasToken || undefined}>
              <summary>
                <Monitor size={20} aria-hidden="true" />
                {t("서버 연결")}
                {hasToken && <Check size={16} aria-label={t("인증 정보 저장됨")} role="img" />}
              </summary>
              <label>
                {t("서버 주소")}
                <input
                  disabled={locked}
                  value={settings.endpoint}
                  onChange={(e) => setSettings({ ...settings, endpoint: e.target.value })}
                  placeholder="ws://127.0.0.1:8765/ws"
                  spellCheck={false}
                />
              </label>
              <label>
                <span className="token-label-row">
                  <span>{t("인증 토큰")}</span>
                  <span className="token-status-badge" data-status={hasToken ? "good" : "warn"}>
                    {hasToken ? t("키체인에 저장됨") : t("설정 필요")}
                  </span>
                </span>
                <input
                  disabled={locked}
                  type="password"
                  autoComplete="off"
                  placeholder={hasToken ? t("변경할 때만 입력") : t("서버 토큰 입력")}
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                />
              </label>
              <div className="token-note sr-only">{t("토큰은 macOS 키체인에만 저장됩니다.")}</div>
              <div className="server-action-row">
                <button
                  type="button"
                  className="import-token"
                  aria-label={t("이 Mac의 서버 토큰 가져오기")}
                  disabled={locked}
                  onClick={() =>
                    void onAct(async () => {
                      await invoke("import_local_token");
                      setHasToken(true);
                      setError("");
                    })
                  }
                >
                  {t("이 Mac에서 가져오기")}
                </button>
                <button
                  type="button"
                  className="test-connection"
                  aria-label={t("서버 연결 테스트")}
                  disabled={locked || probeState.status === "testing"}
                  onClick={() => void onTestConnection()}
                >
                  {probeState.status === "testing" ? (
                    <LoaderCircle size={15} className="busy-icon" aria-hidden="true" />
                  ) : (
                    <Wifi size={15} aria-hidden="true" />
                  )}
                  <span>{t("연결 테스트")}</span>
                </button>
              </div>
              {probeState.status !== "idle" && (
                <p
                  className="connection-probe-status"
                  data-status={probeState.status}
                  role={probeState.status === "error" ? "alert" : "status"}
                >
                  {probeState.status === "ok" ? (
                    <Check size={14} aria-hidden="true" />
                  ) : probeState.status === "error" ? (
                    <TriangleAlert size={14} aria-hidden="true" />
                  ) : (
                    <LoaderCircle size={14} className="busy-icon" aria-hidden="true" />
                  )}
                  <span>
                    {t(probeState.message)}
                    {probeState.models && probeState.models.length > 0 && (
                      <small className="connection-probe-models">
                        {t("로드된 모델: {models}", { models: probeState.models.map((m) => t(m)).join(", ") })}
                      </small>
                    )}
                  </span>
                </p>
              )}
            </details>
            <PersonalContextSettings
              value={settings.personalContext}
              locked={locked}
              onChange={(personalContext) => setSettings({ ...settings, personalContext })}
            />
            <details className="settings-section notification-settings">
              <summary>
                <Bell size={20} aria-hidden="true" />
                <span>{t("회의 알림")}</span>
              </summary>
              <MeetingSuggestionSettings />
            </details>
            <DesktopShortcuts />
            <OfflineRecovery active={active} onRecovered={onRecovered} />
            <CaptureDiagnostics session={snapshot} />
          </div>
          {error && (
            <p role="alert" className="form-error">
              {t(error)}
            </p>
          )}
        </div>
        <div
          ref={setRecordingHost}
          className="settings-content recording-tab-panel"
          role="tabpanel"
          id={`${settingsTabId}-recording-panel`}
          aria-labelledby={`${settingsTabId}-recording-tab`}
          hidden={settingsTab !== "recording"}
        />
        <div className="settings-bottom">
          <button
            className="settings-command"
            aria-label={t("명령 찾기")}
            title={t("명령 찾기 · ⌘ K")}
            aria-keyshortcuts="Meta+K Control+K"
            onClick={onOpenCommands}
          >
            <Keyboard size={20} aria-hidden="true" />
          </button>
          <button
            disabled={settingsTab === "general" ? locked || preferenceSaving : preferenceSaving}
            className="primary"
            aria-label={settingsTab === "general" ? t("설정 저장") : t("기록 설정 완료")}
            onClick={() => (settingsTab === "general" ? void onSave() : onClose())}
          >
            {settingsTab === "general" ? t("저장") : t("완료")}
          </button>
        </div>
      </section>
    </div>
  );
}
