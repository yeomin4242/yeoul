import React, { useRef, useState } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  UI_LOCALE_STORAGE_KEY,
  dateLocale,
  ensureLocaleLoaded,
  getLocale,
  setLocale,
  t,
  useT,
} from "./i18n";
import { enMessages } from "./i18n/en";
import { speakerLabel } from "./speakers";
import { SettingsDialog } from "./components/SettingsDialog";
import { DEFAULT_SETTINGS, IDLE_SNAPSHOT } from "./types/app";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => null) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

function LocaleProbe() {
  const { t: tr, locale, setLocale: change } = useT();
  return (
    <div>
      <span data-testid="locale">{locale}</span>
      <span data-testid="brand">{tr("여울")}</span>
      <span data-testid="speaker">{speakerLabel(1, "matched")}</span>
      <button onClick={() => change("en")}>to-en</button>
      <button onClick={() => change("ko")}>to-ko</button>
    </div>
  );
}

function SettingsHarness() {
  const ref = useRef<HTMLElement | null>(null);
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [tab, setTab] = useState<"general" | "recording">("general");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  return (
    <SettingsDialog
      dialogRef={ref}
      settingsTabId="settings-test"
      settingsTab={tab}
      setSettingsTab={setTab}
      settings={settings}
      setSettings={setSettings}
      locked={false}
      active={false}
      preferenceSaving={false}
      hasToken={true}
      setHasToken={() => {}}
      token={token}
      setToken={setToken}
      error={error}
      setError={setError}
      probeState={{ status: "idle", message: "" }}
      textScale={100}
      setTextScale={() => {}}
      themeMode="light"
      setThemeMode={() => {}}
      windowOpacity={100}
      setWindowOpacity={() => {}}
      compactDensity={false}
      setCompactDensity={() => {}}
      hideTranslatedSource={false}
      setHideTranslatedSource={() => {}}
      snapshot={IDLE_SNAPSHOT}
      setRecordingHost={() => {}}
      onSave={async () => {}}
      onTestConnection={async () => {}}
      onAct={async (fn) => {
        await fn();
      }}
      onClose={() => {}}
      onOpenCommands={() => {}}
      onRecovered={() => {}}
    />
  );
}

describe("i18n", () => {
  beforeEach(() => {
    localStorage.clear();
    setLocale("ko");
  });

  afterEach(() => {
    cleanup();
    setLocale("ko");
    localStorage.clear();
  });

  it("defaults to Korean and lazy-loads English cleanly with storage sync", async () => {
    render(<LocaleProbe />);
    expect(getLocale()).toBe("ko");
    expect(document.documentElement.lang).toBe("ko");
    expect(screen.getByTestId("brand").textContent).toBe("여울");
    expect(screen.getByTestId("speaker").textContent).toBe("화자 1");
    expect(dateLocale()).toBe("ko-KR");

    fireEvent.click(screen.getByRole("button", { name: "to-en" }));
    await act(async () => {
      await ensureLocaleLoaded("en");
    });
    expect(getLocale()).toBe("en");
    expect(localStorage.getItem(UI_LOCALE_STORAGE_KEY)).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(screen.getByTestId("brand").textContent).toBe("Yeoul");
    expect(screen.getByTestId("speaker").textContent).toBe("Speaker 1");
    expect(dateLocale()).toBe("en-US");

    // Cross-window storage event updates subscribers immediately.
    localStorage.setItem(UI_LOCALE_STORAGE_KEY, "ko");
    act(() => {
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: UI_LOCALE_STORAGE_KEY,
          newValue: "ko",
        }),
      );
    });
    expect(screen.getByTestId("locale").textContent).toBe("ko");
    expect(screen.getByTestId("brand").textContent).toBe("여울");
  });

  it("switches SettingsDialog live between Korean and English via the UI language selector", async () => {
    render(<SettingsHarness />);
    expect(screen.getByRole("heading", { name: "설정" })).toBeTruthy();
    const selector = screen.getByLabelText("화면 언어") as HTMLSelectElement;
    expect(selector.value).toBe("ko");

    fireEvent.change(selector, { target: { value: "en" } });
    expect(await screen.findByRole("heading", { name: "Settings" })).toBeTruthy();
    expect(screen.getByLabelText("Interface language")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "General" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Recording" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save settings" })).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Interface language"), {
      target: { value: "ko" },
    });
    expect(screen.getByRole("heading", { name: "설정" })).toBeTruthy();
  });

  it("keeps placeholder variables identical between Korean keys and English values", async () => {
    await ensureLocaleLoaded("en");
    const extractPlaceholders = (text: string) =>
      [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

    for (const [ko, en] of Object.entries(enMessages)) {
      expect(en.trim().length, `Empty translation for "${ko}"`).toBeGreaterThan(0);
      expect(
        extractPlaceholders(en),
        `Placeholder mismatch for "${ko}" -> "${en}"`,
      ).toEqual(extractPlaceholders(ko));
    }
    expect(t("화자 {id}", { id: 3 }, "ko")).toBe("화자 3");
    expect(t("화자 {id}", { id: 3 }, "en")).toBe("Speaker 3");
  });
});
