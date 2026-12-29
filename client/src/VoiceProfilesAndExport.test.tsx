import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { emptyAnnotations } from "./annotations";
import { MeetingTranscriptSection } from "./components/library/MeetingTranscriptSection";
import type { MeetingDetail } from "./components/library/types";
import { MeetingTools } from "./MeetingTools";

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
  annotations: { ...emptyAnnotations(), aliases: { "1": "Alex" } },
  captions: [
    {
      id: "C000001",
      key: "s1:u1",
      session_id: "s1",
      source: "mic",
      language: "en",
      target_language: "ko",
      start_sample: 16000 * 9,
      end_sample: 16000 * 14,
      text: "GraphQL latency dropped by 40%.",
      translation: "GraphQL 지연 시간이 40% 줄었습니다.",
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

it("enrolls and deletes saved speaker voice profiles from MeetingTools", async () => {
  const onSynced = vi.fn();
  const profile = { id: "vp-1", name: "Alex", sample_count: 3, created_at: 1, updated_at: 2 };
  bridge.invoke.mockImplementation((_cmd, args) => {
    const op = args?.request?.op;
    if (op === "voice_profiles") return Promise.resolve([]);
    if (op === "enroll_voice_profile") {
      return Promise.resolve({
        profile,
        profiles: [profile],
        annotations: { ...emptyAnnotations(), revision: 1, aliases: { "1": "Alex" } },
      });
    }
    if (op === "delete_voice_profile") return Promise.resolve([]);
    return Promise.resolve({});
  });

  render(
    <MeetingTools
      scope={{ key: "m1", meetingId: "m1", persistent: true }}
      state={emptyAnnotations()}
      captions={[{ key: "s1:u1", number: 1, status: "matched", text: "Hello", time: "00:00" }]}
      update={async () => emptyAnnotations()}
      onJump={() => {}}
      canEnrollVoice
      onAnnotationsSynced={onSynced}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "화자 관리" }));
  fireEvent.change(screen.getByLabelText("화자 1 이름"), { target: { value: "Alex" } });
  fireEvent.click(screen.getByRole("button", { name: "화자 1 목소리 기억" }));

  await waitFor(() =>
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", {
      request: { op: "enroll_voice_profile", meeting_id: "m1", speaker_id: 1, name: "Alex" },
    }),
  );
  await screen.findByText("‘Alex’ 목소리를 기억했습니다. 다음 회의부터 자동으로 매칭됩니다.");
  expect(onSynced).toHaveBeenCalledOnce();
  expect(screen.getByText("기억된 목소리 (1명)")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Alex 목소리 삭제" }));
  await waitFor(() =>
    expect(bridge.invoke).toHaveBeenCalledWith("library_request", {
      request: { op: "delete_voice_profile", profile_id: "vp-1" },
    }),
  );
  await screen.findByText("‘Alex’ 기억된 목소리를 삭제했습니다.");
});

it("copies shareable Notion/Slack Markdown and downloads SRT/VTT from transcript toolbar", async () => {
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:sub"), revokeObjectURL: vi.fn() }));
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  bridge.invoke.mockResolvedValue(null);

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

  fireEvent.click(screen.getByRole("button", { name: "Notion·Slack용 Markdown 복사" }));
  await waitFor(() => expect(bridge.invoke).toHaveBeenCalledWith("copy_notes", expect.any(Object)));
  const copiedText = bridge.invoke.mock.calls[0][1].text as string;
  expect(copiedText).toContain("Alex");
  expect(copiedText).toContain("`00:09`");
  expect(copiedText).toContain("> GraphQL 지연 시간이 40% 줄었습니다.");

  fireEvent.click(screen.getByRole("button", { name: "SRT 자막 파일 저장" }));
  fireEvent.click(screen.getByRole("button", { name: "VTT 자막 파일 저장" }));
  expect(clickSpy).toHaveBeenCalledTimes(2);
});
