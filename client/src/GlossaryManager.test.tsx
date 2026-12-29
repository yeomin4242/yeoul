import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { GlossaryManager } from "./GlossaryManager";
import { MeetingLibrary } from "./MeetingLibrary";

const bridge = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => bridge);

beforeEach(() => {
  bridge.invoke.mockReset();
  localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("loads glossary, quick-adds Kubernetes with spellings, prevents duplicates, and saves", async () => {
  bridge.invoke.mockImplementation((_cmd, args) => {
    if (args?.request?.op === "glossary") {
      return Promise.resolve({
        revision: 1,
        entries: [{ term: "GraphQL", translations: { ko: "GraphQL" }, enabled: true }],
      });
    }
    if (args?.request?.op === "save_glossary") {
      return Promise.resolve({
        revision: 2,
        entries: args.request.entries,
      });
    }
    return Promise.resolve({});
  });

  render(<GlossaryManager disabled={false} />);
  await screen.findByText("GraphQL");
  expect(screen.getByText("총 1 / 100개 · 사용 중 1개")).toBeTruthy();

  fireEvent.change(screen.getByLabelText("새 용어 기본 표기"), { target: { value: "Kubernetes" } });
  fireEvent.change(screen.getByLabelText("새 용어 한국어 표기"), { target: { value: "쿠버네티스" } });
  fireEvent.change(screen.getByLabelText("새 용어 영어 표기"), { target: { value: "Kubernetes" } });
  fireEvent.click(screen.getByRole("button", { name: "용어 추가" }));

  expect(screen.getByText("Kubernetes")).toBeTruthy();
  expect(screen.getByText("한국어: 쿠버네티스")).toBeTruthy();
  expect(screen.getByText("총 2 / 100개 · 사용 중 2개")).toBeTruthy();

  // Reject case-insensitive duplicate.
  fireEvent.change(screen.getByLabelText("새 용어 기본 표기"), { target: { value: "KUBERNETES" } });
  fireEvent.click(screen.getByRole("button", { name: "용어 추가" }));
  expect(screen.getByRole("alert").textContent).toContain("이미 등록된 용어입니다.");

  // Save glossary via RPC.
  fireEvent.click(screen.getByRole("button", { name: "용어 사전 저장" }));
  await waitFor(() =>
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", {
      request: {
        op: "save_glossary",
        expected_revision: 1,
        entries: [
          { term: "GraphQL", translations: { ko: "GraphQL" }, enabled: true },
          { term: "Kubernetes", translations: { ko: "쿠버네티스", en: "Kubernetes" }, enabled: true },
        ],
      },
    })
  );
  await screen.findByText("용어 사전을 저장했습니다.");
});

it("supports filtering, toggling, inline editing, and deleting terms", async () => {
  bridge.invoke.mockResolvedValue({
    revision: 3,
    entries: [
      { term: "WebRTC", translations: { ko: "웹RTC(WebRTC)" }, enabled: true },
      { term: "Postgres", translations: { ko: "포스트그레스" }, enabled: true },
    ],
  });

  render(<GlossaryManager disabled={false} />);
  await screen.findByText("WebRTC");

  // Search filter narrows list.
  fireEvent.change(screen.getByLabelText("등록된 용어 검색"), { target: { value: "포스트그레스" } });
  expect(screen.queryByText("WebRTC")).toBeNull();
  expect(screen.getByText("Postgres")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("등록된 용어 검색"), { target: { value: "" } });

  // Toggle enabled off.
  const toggle = screen.getByLabelText("WebRTC 사용") as HTMLInputElement;
  fireEvent.click(toggle);
  expect(toggle.checked).toBe(false);
  expect(screen.getByText("총 2 / 100개 · 사용 중 1개")).toBeTruthy();

  // Inline edit all-language editor.
  fireEvent.click(screen.getByRole("button", { name: "편집 WebRTC" }));
  fireEvent.change(screen.getByLabelText("English 선호 표기"), { target: { value: "Web Real-Time Communication" } });
  fireEvent.click(screen.getByRole("button", { name: "접기 WebRTC" }));
  expect(screen.getByText("English: Web Real-Time Communication")).toBeTruthy();

  // Delete entry.
  fireEvent.click(screen.getByRole("button", { name: "Postgres 제거" }));
  expect(screen.queryByText("Postgres")).toBeNull();
});

it("opens the Glossary tab from MeetingLibrary and switches back to meetings", async () => {
  bridge.invoke.mockImplementation((_cmd, args) => {
    const op = args?.request?.op;
    if (op === "retention_touch") return Promise.resolve({ source_version: "v1", retired_session_ids: [] });
    if (op === "list") return Promise.resolve([]);
    if (op === "list_page") return Promise.resolve({ items: [], next_cursor: null, source_version: "v1", total: 0 });
    if (op === "catalog") return Promise.resolve({ folders: [], tags: [], trash_count: 0 });
    if (op === "glossary") {
      return Promise.resolve({
        revision: 0,
        entries: [{ term: "Kubernetes", translations: { ko: "쿠버네티스" }, enabled: true }],
      });
    }
    return Promise.resolve({});
  });

  render(<MeetingLibrary active={false} onClose={vi.fn()} />);
  const tab = screen.getByRole("button", { name: "용어 사전" });
  fireEvent.click(tab);
  expect(tab.getAttribute("aria-pressed")).toBe("true");
  await screen.findByText("Kubernetes");

  const meetingsTab = screen.getByRole("button", { name: "지난 회의" });
  fireEvent.click(meetingsTab);
  expect(meetingsTab.getAttribute("aria-pressed")).toBe("true");
  expect(tab.getAttribute("aria-pressed")).toBe("false");
});

it("bulk-imports CSV and JSON lines while skipping duplicates and exports CSV/JSON", async () => {
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:glossary"), revokeObjectURL: vi.fn() }));
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  bridge.invoke.mockResolvedValue({
    revision: 2,
    entries: [{ term: "GraphQL", translations: { ko: "GraphQL" }, enabled: true }],
  });

  render(<GlossaryManager disabled={false} />);
  await screen.findByText("GraphQL");

  fireEvent.click(screen.getByRole("button", { name: "일괄 가져오기 · 내보내기" }));
  fireEvent.change(screen.getByLabelText("여러 줄 용어 또는 CSV·JSON 붙여넣기"), {
    target: {
      value: "term,ko,en\nGraphQL,중복,GraphQL\nWebRTC,웹RTC,WebRTC\nKubernetes,쿠버네티스,Kubernetes",
    },
  });
  fireEvent.click(screen.getByRole("button", { name: "목록에 일괄 추가" }));

  expect(screen.getByText("WebRTC")).toBeTruthy();
  expect(screen.getByText("Kubernetes")).toBeTruthy();
  expect(screen.getByText("2개 용어를 추가했습니다. · 중복 1개 제외")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "CSV 내보내기" }));
  expect(clickSpy).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "JSON 내보내기" }));
  expect(clickSpy).toHaveBeenCalledTimes(2);
});
