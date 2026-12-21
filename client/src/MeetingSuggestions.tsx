import { RecordingToggle } from "./ui/RecordingToggle";
import { HelpDisclosure } from "./ui/HelpDisclosure";
import React, { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { Bell, BellOff, Clock, Eye, Mic, Play, Square, X } from "lucide-react";
import { useTextScale, useTheme } from "./accessibility";
import { dateLocale, UiLocale, useT } from "./i18n";

export type MeetingApp = "zoom" | "teams" | "slack" | "webex";
export interface MeetingProposal {
  id: string;
  kind: "start" | "end" | "preview";
  apps: MeetingApp[];
}
export interface SuggestionState {
  enabled: boolean;
  apps: MeetingApp[];
  snoozedUntil: number;
  status: "off" | "checking" | "ready" | "unsupported" | "unavailable" | "snoozed";
  suggestion: MeetingProposal | null;
}

const ALL_APPS: MeetingApp[] = ["zoom", "teams", "slack", "webex"];
const initial: SuggestionState = {
  enabled: true,
  apps: ALL_APPS,
  snoozedUntil: 0,
  status: "checking",
  suggestion: null,
};
const appNames: Record<MeetingApp, string> = {
  zoom: "Zoom",
  teams: "Microsoft Teams",
  slack: "Slack huddle",
  webex: "Webex",
};
const appList = (apps: MeetingApp[]) => apps.map((app) => appNames[app] ?? app).join(" · ");

function useSuggestions() {
  const [state, setState] = useState(initial);
  const [error, setError] = useState("");
  const revision = useRef(0);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    let disposed = false;
    let stop: (() => void) | undefined;
    const before = revision.current;
    void listen<SuggestionState>("meeting-suggestion-state", (event) => {
      if (!disposed && event.payload) {
        revision.current++;
        setState(event.payload);
        setError("");
      }
    })
      .then((value) => {
        if (disposed) value();
        else stop = value;
      })
      .catch(() => {
        if (!disposed) setError("시작 제안 상태를 구독하지 못했습니다.");
      });
    void invoke<SuggestionState>("meeting_suggestion_state")
      .then((value) => {
        if (!disposed && before === revision.current && value && typeof value.enabled === "boolean") {
          setState(value);
        }
      })
      .catch(() => {
        if (!disposed) setError("시작 제안 상태를 확인하지 못했습니다.");
      });
    return () => {
      disposed = true;
      alive.current = false;
      stop?.();
    };
  }, []);
  const request = async (name: string, args: Record<string, unknown>) => {
    const before = revision.current;
    setError("");
    try {
      const next = await invoke<SuggestionState>(name, args);
      if (alive.current && revision.current === before && next) {
        revision.current++;
        setState(next);
      }
      return true;
    } catch (e) {
      if (alive.current) setError(String(e));
      return false;
    }
  };
  return { state, error, request };
}

type Translate = (ko: string, params?: Record<string, string | number>) => string;
const statusText = (state: SuggestionState, t: Translate, locale: UiLocale) =>
  ({
    off: t("시작 제안 꺼짐"),
    checking: t("앱의 마이크 사용 상태 확인 중…"),
    ready: t("지원 앱의 마이크 사용을 확인하고 있습니다."),
    unsupported: t(
      "자동 제안은 macOS 14.2 이상에서 사용할 수 있습니다. 자막은 직접 시작할 수 있어요.",
    ),
    unavailable: t(
      "앱의 마이크 사용을 확인하지 못했습니다. 자막은 직접 시작할 수 있어요.",
    ),
    snoozed: t("{time}까지 알림을 쉬고 있습니다.", {
      time: new Date(state.snoozedUntil * 1000).toLocaleTimeString(dateLocale(locale), {
        hour: "2-digit",
        minute: "2-digit",
      }),
    }),
  })[state.status];

export function MeetingSuggestionSettings() {
  const { t, locale } = useT();
  const { state, error, request } = useSuggestions();
  const [busy, setBusy] = useState(false);
  const previewOpener = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let disposed = false;
    let stop: (() => void) | undefined;
    void listen<{ kind?: string }>("show-meeting-suggestion", (event) => {
      if (event.payload?.kind === "preview") {
        previewOpener.current?.scrollIntoView?.({ block: "center" });
        previewOpener.current?.focus({ preventScroll: true });
      }
    })
      .then((value) => {
        if (disposed) value();
        else stop = value;
      })
      .catch(() => {});
    return () => {
      disposed = true;
      stop?.();
    };
  }, []);

  const configure = async (enabled: boolean, apps: MeetingApp[]) => {
    setBusy(true);
    try {
      await request("meeting_suggestion_configure", { enabled, apps });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="meeting-suggestion-settings" aria-label={t("회의 시작 제안")}>
      <h3 className="sr-only">{t("회의 시작·종료 제안")}</h3>
      <div className="suggestion-settings-row">
        <RecordingToggle
          label={t("회의 시작 시 녹음 알림 받기")}
          shortLabel={t("알림 받기")}
          checked={state.enabled}
          disabled={busy || state.apps.length === 0}
          onChange={(enabled) => void configure(enabled, state.apps)}
        >
          <Bell size={20} />
        </RecordingToggle>
        <div className="suggestion-settings-actions">
          <button
            ref={previewOpener}
            title={t("알림 화면 미리보기")}
            aria-label={t("알림 화면 미리보기")}
            disabled={busy}
            onClick={(event) => {
              event.currentTarget.focus();
              void request("meeting_suggestion_preview", {});
            }}
          >
            <Eye size={20} aria-hidden="true" />
            <span>{t("미리보기")}</span>
          </button>
          <HelpDisclosure label={t("감지 방식 안내")}>
            <p>
              {t(
                "Zoom·Teams·Slack·Webex에서 마이크가 켜지면 화면 우측 상단에 녹음 시작 알림이 뜹니다. 알림에서 직접 녹음을 시작하거나 건너뛸 수 있어요.",
              )}
            </p>
            <p>
              {t(
                "앱 이름과 마이크 사용 상태만 이 Mac에서 확인합니다. 동의 없이 자동으로 녹음을 시작하거나 음성·화면 내용을 전송하지 않습니다.",
              )}
            </p>
          </HelpDisclosure>
        </div>
      </div>
      <fieldset disabled={busy} hidden={!state.enabled}>
        <legend>{t("제안할 회의 앱")}</legend>
        {ALL_APPS.map((app) => (
          <label className="check-label" key={app}>
            <input
              type="checkbox"
              checked={state.apps.includes(app)}
              disabled={state.apps.length === 1 && state.apps.includes(app)}
              onChange={(e) =>
                void configure(
                  state.enabled,
                  e.target.checked
                    ? [...state.apps, app]
                    : state.apps.filter((value) => value !== app),
                )
              }
            />
            {appNames[app]}
          </label>
        ))}
      </fieldset>
      <p role="status" className={["off", "ready"].includes(state.status) ? "sr-only" : undefined}>
        {statusText(state, t, locale)}
      </p>
      {state.enabled && state.snoozedUntil > 0 && state.status === "snoozed" && (
        <button disabled={busy} onClick={() => void configure(true, state.apps)}>
          {t("지금 알림 다시 받기")}
        </button>
      )}
      {error && <p role="alert">{t(error)}</p>}
    </section>
  );
}

export function MeetingSuggestionBanner({
  active,
  onControlFocus,
  onStartRecording,
  onStopRecording,
}: {
  active: boolean;
  onControlFocus: (kind: "start" | "end") => void;
  onStartRecording?: () => void;
  onStopRecording?: () => void;
}) {
  const { t } = useT();
  const { state, error, request } = useSuggestions();
  const ref = useRef<HTMLElement>(null);
  const proposal = state.suggestion;

  useEffect(() => {
    let disposed = false;
    let stop: (() => void) | undefined;
    void listen("show-meeting-suggestion", () => {
      ref.current?.scrollIntoView?.({ block: "center" });
      ref.current?.focus({ preventScroll: true });
    })
      .then((value) => {
        if (disposed) value();
        else stop = value;
      })
      .catch(() => {});
    return () => {
      disposed = true;
      stop?.();
    };
  }, []);

  if (
    !proposal ||
    proposal.kind === "preview" ||
    (proposal.kind === "start" && active) ||
    (proposal.kind === "end" && !active)
  ) {
    return null;
  }

  return (
    <aside ref={ref} tabIndex={-1} className="meeting-suggestion-banner" aria-label={t("회의 자막 제안")}>
      <div role="status">
        <Bell size={18} aria-hidden="true" />
        <strong>
          {proposal.kind === "start" ? t("회의 녹음을 시작할까요?") : t("회의 녹음을 종료할까요?")}
        </strong>
      </div>
      <p>
        {appList(proposal.apps)}
        {proposal.kind === "end" && ` · ${t("일시적인 음소거일 수 있어요.")}`}
      </p>
      <div>
        <button
          className="primary"
          title={proposal.kind === "start" ? t("지금 바로 녹음 시작") : t("지금 녹음 종료")}
          onClick={() => {
            if (proposal.kind === "start" && onStartRecording) {
              void request("meeting_suggestion_action", { id: proposal.id, action: "dismiss" });
              onStartRecording();
            } else if (proposal.kind === "end" && onStopRecording) {
              void request("meeting_suggestion_action", { id: proposal.id, action: "dismiss" });
              onStopRecording();
            } else {
              onControlFocus(proposal.kind === "end" ? "end" : "start");
            }
          }}
        >
          {proposal.kind === "start" ? t("녹음 시작") : t("녹음 종료")}
        </button>
        <button
          title={t("이번 사용은 건너뛰기")}
          aria-label={t("이번 사용은 건너뛰기")}
          onClick={() =>
            void request("meeting_suggestion_action", { id: proposal.id, action: "dismiss" })
          }
        >
          <BellOff size={20} aria-hidden="true" />
        </button>
        <button
          title={t("15분 뒤 다시 알림")}
          aria-label={t("15분 뒤 다시 알림")}
          onClick={() =>
            void request("meeting_suggestion_action", { id: proposal.id, action: "snooze" })
          }
        >
          <Clock size={20} aria-hidden="true" />
          <span aria-hidden="true">{t("15분")}</span>
        </button>
      </div>
      {error && <p role="alert">{t(error)}</p>}
    </aside>
  );
}

export function MeetingSuggestionToast() {
  useTextScale();
  useTheme();
  const { t } = useT();
  const { state, error, request } = useSuggestions();
  const [busy, setBusy] = useState(false);
  const proposal = state.suggestion;

  const documentTitle = t("여울 · 회의 제안");
  useEffect(() => {
    const before = document.title;
    document.title = documentTitle;
    return () => {
      document.title = before;
    };
  }, [documentTitle]);

  const action = async (value: string) => {
    if (!proposal) return;
    setBusy(true);
    try {
      await request("meeting_suggestion_action", { id: proposal.id, action: value });
    } finally {
      setBusy(false);
    }
  };
  const escapeState = useRef({ proposal, busy, action });
  escapeState.current = { proposal, busy, action };

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      const current = escapeState.current;
      if (event.key === "Escape" && !event.isComposing && current.proposal && !current.busy) {
        event.preventDefault();
        void current.action("dismiss");
      }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, []);

  return (
    <main className="meeting-suggestion-toast">
      <div className="suggestion-toast-heading">
        <span>
          <Mic size={20} aria-hidden="true" />
          {t("여울")}
        </span>
        {proposal && (
          <button aria-label={t("제안 닫기")} disabled={busy} onClick={() => void action("dismiss")}>
            <X size={20} />
          </button>
        )}
      </div>
      {proposal ? (
        <>
          <h1>
            {proposal.kind === "preview"
              ? t("알림 미리보기")
              : proposal.kind === "start"
                ? t("회의 녹음을 시작할까요?")
                : t("회의 녹음을 종료할까요?")}
          </h1>
          <p className="suggestion-apps">
            {proposal.kind === "preview" ? `${t("예시")} · ` : ""}
            {appList(proposal.apps)}
          </p>
          <p>
            {proposal.kind === "preview"
              ? t(
                  "회의가 시작되면 이렇게 우측 상단에 알림이 뜹니다. 직접 누르기 전에는 녹음하지 않습니다.",
                )
              : proposal.kind === "start"
                ? t("지금 바로 실시간 자막과 녹음을 시작할 수 있어요.")
                : t("회의가 끝났는지 확인해 주세요. 잠시 음소거한 상태일 수도 있습니다.")}
          </p>
          <div className="suggestion-toast-actions">
            {proposal.kind === "start" ? (
              <>
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => void action("start")}
                >
                  <Play size={15} fill="currentColor" aria-hidden="true" />
                  {t("녹음 시작")}
                </button>
                <button disabled={busy} onClick={() => void action("open")}>
                  {t("여울 열기")}
                </button>
              </>
            ) : proposal.kind === "end" ? (
              <>
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => void action("stop")}
                >
                  <Square size={14} aria-hidden="true" />
                  {t("녹음 종료")}
                </button>
                <button disabled={busy} onClick={() => void action("open")}>
                  {t("여울 열기")}
                </button>
              </>
            ) : (
              <button className="primary" disabled={busy} onClick={() => void action("open")}>
                {t("여울 열기")}
              </button>
            )}
            <button
              title={t("이번 사용은 건너뛰기")}
              aria-label={t("이번 사용은 건너뛰기")}
              disabled={busy}
              onClick={() => void action("dismiss")}
            >
              <BellOff size={18} aria-hidden="true" />
            </button>
            {proposal.kind !== "preview" && (
              <button
                title={t("15분 뒤 다시 알림")}
                aria-label={t("15분 뒤 다시 알림")}
                disabled={busy}
                onClick={() => void action("snooze")}
              >
                <Clock size={18} aria-hidden="true" />
                <span aria-hidden="true">{t("15분")}</span>
              </button>
            )}
          </div>
        </>
      ) : (
        <p role="status">{t("현재 확인할 제안이 없습니다.")}</p>
      )}
      {error && <p role="alert">{t(error)}</p>}
    </main>
  );
}
