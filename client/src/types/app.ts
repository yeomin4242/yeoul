import { PersonalContext, emptyPersonalContext } from "../PersonalContext";
import { ReferenceDocument } from "../MeetingContext";
import { t } from "../i18n";
import { type Lang } from "../languages";

export const friendlyModelName = (id: string): string =>
  ({
    cohere_asr: "Cohere Transcribe 2.0",
    qwen_asr: "Qwen3-ASR 1.7B",
    omni: t("omniASR Hybrid (벵골·크메르)"),
    omni_asr: t("omniASR (벵골·크메르)"),
    qwen_mt: "Qwen 3.8 27B",
    qwen: "Qwen 3.8 27B",
    translate: "Qwen 3.8 27B",
  } as Record<string, string>)[id] ?? id;

export interface Settings {
  personalContext: PersonalContext;
  endpoint: string;
  languages: Lang[];
  translationLanguage: Lang | null;
  fallbackLanguage: Lang | null;
  transcriptionOnly?: boolean;
  micLanguage: Lang;
  systemLanguage: Lang;
  micEnabled: boolean;
  systemEnabled: boolean;
  saveTranscript: boolean;
  saveAudio?: boolean;
  offlineRecovery?: boolean;
  autoNotes: boolean;
  autoNotesLanguage: "ko" | "en";
  contextEnabled: boolean;
  meetingTopic: string;
  referenceDocuments: ReferenceDocument[];
}

export interface Snapshot {
  phase: string;
  message: string;
  sessionId: string | null;
  endedMeetingId?: string | null;
  micStatus: string;
  systemStatus: string;
  micLevel: number;
  systemLevel: number;
  paused: boolean;
  micEnabled: boolean;
  systemEnabled: boolean;
  micChunks?: number;
  systemChunks?: number;
}

export const DEFAULT_SETTINGS: Settings = {
  personalContext: emptyPersonalContext,
  endpoint: "ws://127.0.0.1:8765/ws",
  languages: ["ko", "en"],
  translationLanguage: "ko",
  fallbackLanguage: "en",
  micLanguage: "ko",
  systemLanguage: "en",
  micEnabled: true,
  systemEnabled: true,
  saveTranscript: true,
  autoNotes: false,
  autoNotesLanguage: "ko",
  contextEnabled: false,
  meetingTopic: "",
  referenceDocuments: [],
};

export const IDLE_SNAPSHOT: Snapshot = {
  phase: "idle",
  message: "서버에 연결해 주세요.",
  sessionId: null,
  micStatus: "대기",
  systemStatus: "대기",
  micLevel: 0,
  systemLevel: 0,
  paused: false,
  micEnabled: true,
  systemEnabled: true,
};
