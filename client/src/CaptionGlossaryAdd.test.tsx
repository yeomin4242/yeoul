import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { emptyAnnotations } from "./annotations";
import { MeetingTranscriptSection } from "./components/library/MeetingTranscriptSection";
import type { MeetingDetail } from "./components/library/types";

const bridge = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => bridge);

const sampleDetail: MeetingDetail = {
  id: "m1",
  title: "Q3 Mobile Release",
  started_at: 1700000000,
  ended_at: 1700000600,
  status: "completed",
  languages: ["ko", "en"],
  caption_count: 1,
  notes: null,
  notices: [],
  captions: [
    {
      id: "C000001",
      key: "s1:u1",
      session_id: "s1",
      source: "mic",
      language: "en",
      target_language: "ko",
      start_sample: 0,
      end_sample: 32000,
      text: "We should ship the WebRTC reconnect patch.",
      translation: "웹RTC 재연결 패치를 배포해야 합니다.",
      status: "ok",
      speaker_id: 1,
      speaker_status: "matched",
    },
  ],
};

beforeEach(() => {
  bridge.invoke.mockReset();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("adds a glossary term directly from a transcript caption using quick word chips and syncs glossary", async () => {
  const updatedEvent = vi.fn();
  window.addEventListener("yeoul-glossary-updated", updatedEvent);
  bridge.invoke.mockImplementation((_cmd, args) => {
    if (args?.request?.op === "glossary") {
      return Promise.resolve({
        revision: 4,
        entries: [{ term: "GraphQL", translations: { ko: "GraphQL" }, enabled: true }],
      });
    }
    if (args?.request?.op === "save_glossary") {
      return Promise.resolve({ revision: 5, entries: args.request.entries });
    }
    return Promise.resolve({});
  });

  render(
    <MeetingTranscriptSection
      detail={sampleDetail}
      active={false}
      busy={null}
      interactionBusy={false}
      editing={false}
      metadataDirty={false}
      templateDirty={false}
      playing=""
      showTranscript
      onToggleTranscript={() => {}}
      transcriptQuery=""
      onTranscriptQueryChange={() => {}}
      transcriptSpeaker={null}
      onTranscriptSpeakerChange={() => {}}
      annotationsSaving={false}
      onUpdateAnnotation={async () => emptyAnnotations()}
      sectionBusy={false}
      onLoadMoreCaptions={() => {}}
      onSelectTimeline={() => {}}
      onQuestionBusy={() => {}}
      onTranscriptDeleted={() => {}}
      onError={() => {}}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "00:00 자막에서 용어 추가" }));
  fireEvent.click(screen.getByRole("button", { name: "WebRTC" }));
  fireEvent.change(screen.getByLabelText("등록할 용어 한국어 표기"), {
    target: { value: "웹RTC(WebRTC)" },
  });
  fireEvent.click(screen.getByRole("button", { name: "용어 사전에 저장" }));

  await waitFor(() =>
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", {
      request: {
        op: "save_glossary",
        expected_revision: 4,
        entries: [
          { term: "GraphQL", translations: { ko: "GraphQL" }, enabled: true },
          { term: "WebRTC", translations: { ko: "웹RTC(WebRTC)" }, enabled: true },
        ],
      },
    }),
  );
  await screen.findByText("‘WebRTC’ 용어 사전에 추가했습니다.");
  expect(updatedEvent).toHaveBeenCalledOnce();
  window.removeEventListener("yeoul-glossary-updated", updatedEvent);
});
