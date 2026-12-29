import { invoke } from "../../api";
import { dateLocale, t, type UiLocale } from "../../i18n";
import type { AnnotationState } from "../../annotations";
import type { ArchiveFields, LibraryFilters, SearchMatch } from "../../ArchiveControls";
import type { AutoNotesStatus } from "../../AutoNotes";
import type { PageState } from "../../archiveReader";
import { CaptionPart, partKey, readParts } from "../../captionParts";
import type { AudioTrack } from "../../MeetingAudio";
import type { ReferenceContext } from "../../MeetingContext";
import type { PreparationUse } from "../../MeetingPreparations";
import type { ReviewItem } from "../../MeetingReview";
import type { NotesFormat } from "../../NoteTemplates";
import type { PersonalContext } from "../../PersonalContext";

export interface MeetingSummary extends ArchiveFields {
  id: string;
  title: string;
  started_at: number;
  ended_at: number | null;
  status: "recording" | "completed" | "interrupted";
  caption_count: number;
  notes: string | null;
  auto_notes?: AutoNotesStatus | null;
  match?: SearchMatch;
}

export interface Caption {
  session_id?: string;
  session_ordinal?: number;
  parts?: CaptionPart[];
  parentKey?: string;
  partIndex?: number;
  id: string;
  key?: string;
  source: "mic" | "system";
  speaker_id?: number | null;
  speaker_status?: string;
  language: string;
  target_language: string;
  text: string;
  translation: string | null;
  status: string;
  start_sample: number;
  end_sample: number;
}

export function captionParts(c: Caption): Caption[] {
  const parts = readParts(c.parts, c.text, c.start_sample, c.end_sample);
  return parts.length
    ? parts.map((p) => ({
        ...c,
        ...p,
        parts: undefined,
        parentKey: c.key ?? c.id,
        key: partKey(c.key ?? c.id, p.index),
        partIndex: p.index,
      }))
    : [c];
}

export interface MeetingDetail extends MeetingSummary {
  page_state?: PageState;
  available_references?: string[];
  personal_context?: PersonalContext | null;
  languages: string[];
  reference_context?: ReferenceContext | null;
  prepared_agenda?: PreparationUse | null;
  captions: Caption[];
  notices: string[];
  transcript_storage?: { deleted_at: number; erased_through_ordinal: number; revision?: number };
  snapshots?: MeetingSnapshot[];
  recordings?: AudioTrack[];
  can_undo_retranscribe?: boolean;
  review_items?: ReviewItem[];
  recovered_segments?: {
    segment_id: string;
    source: string;
    text: string;
    language: string;
    translation: string;
    target_language: string;
  }[];
  annotations?: AnnotationState;
  note_sources?: Record<string, string>;
  notes_format?: NotesFormat;
}

export function mergeMeetingDetail(previous: MeetingDetail, incoming: MeetingDetail): MeetingDetail {
  const next = { ...previous, ...incoming };
  if (!incoming.page_state) {
    delete next.page_state;
    delete next.available_references;
  }
  if ((previous.notes_revision ?? -1) > (incoming.notes_revision ?? -1)) {
    next.notes = previous.notes;
    next.note_sources = previous.note_sources;
    next.notes_format = previous.notes_format;
    next.notes_revision = previous.notes_revision;
    next.available_references =
      previous.available_references ?? [
        ...previous.captions.map((c) => c.id),
        ...(previous.snapshots ?? []).map((s) => s.id),
        ...Object.keys(previous.note_sources ?? {}).filter((id) => /^N\d{6,}$/.test(id)),
      ];
  }
  if ((previous.metadata_revision ?? -1) > (incoming.metadata_revision ?? -1)) {
    next.title = previous.title;
    next.folder = previous.folder;
    next.tags = previous.tags;
    next.favorite = previous.favorite;
    next.metadata_revision = previous.metadata_revision;
  }
  if ((previous.annotations?.revision ?? -1) > (incoming.annotations?.revision ?? -1)) {
    next.annotations = previous.annotations;
  }
  const old = new Map(previous.captions.map((c) => [c.id, c]));
  next.captions = next.captions.map((c) => {
    const p = old.get(c.id);
    return p && p.status !== "translation_pending" && c.status === "translation_pending" ? p : c;
  });
  const priorErasure = previous.transcript_storage?.revision ?? 0;
  const nextErasure = incoming.transcript_storage?.revision ?? 0;
  if (
    priorErasure > nextErasure ||
    (priorErasure === nextErasure &&
      (previous.transcript_storage?.erased_through_ordinal ?? -1) >
        (incoming.transcript_storage?.erased_through_ordinal ?? -1))
  ) {
    next.transcript_storage = previous.transcript_storage;
    next.captions = previous.captions;
    next.caption_count = previous.caption_count;
    next.review_items = previous.review_items;
    next.recovered_segments = previous.recovered_segments;
  }
  if (
    priorErasure === nextErasure &&
    (previous.transcript_storage?.erased_through_ordinal ?? -1) ===
      (incoming.transcript_storage?.erased_through_ordinal ?? -1) &&
    previous.caption_count > incoming.caption_count
  ) {
    next.captions = previous.captions;
    next.caption_count = previous.caption_count;
  }
  return next;
}

export interface MeetingSnapshot {
  session_id?: string;
  session_sample?: number | null;
  id: string;
  capture_id: string;
  captured_at: number;
  elapsed_ms: number;
  app_name: string;
  window_title: string;
  ocr_text: string;
  width: number;
  height: number;
}

export interface SnapshotImage extends MeetingSnapshot {
  jpeg_base64: string;
}

export type LibraryRequest = {
  op:
    | "list"
    | "get"
    | "generate"
    | "save_notes"
    | "delete"
    | "get_snapshot"
    | "delete_snapshot"
    | "trash"
    | "restore_trash";
  meeting_id?: string;
  query?: string;
  filters?: LibraryFilters;
  expected_revision?: number;
  notes?: string;
  snapshot_id?: string;
  thumbnail?: boolean;
  style?: "topics" | "structured" | "template";
  template_id?: string;
  language?: "ko" | "en";
};

export const rawRequest = <T,>(value: LibraryRequest) =>
  invoke<T>("library_request", { request: value });

export const formatDate = (value: number, locale?: UiLocale) =>
  new Date(value * 1000).toLocaleString(dateLocale(locale), {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

export const compactDate = (value: number) => {
  const d = new Date(value * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear() === new Date().getFullYear() ? "" : d.getFullYear() + "."}${pad(
    d.getMonth() + 1,
  )}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

export const statusLabel = {
  get recording() {
    return t("기록 중");
  },
  get completed() {
    return t("종료");
  },
  get interrupted() {
    return t("연결 중단");
  },
};

export const failure = (error: unknown) =>
  typeof error === "string"
    ? error
    : error instanceof Error
      ? error.message
      : t("요청을 처리하지 못했습니다. 서버 연결을 확인해 주세요.");

export const meetingDuration = (startedAt: number, endedAt: number | null, locale?: UiLocale) => {
  if (endedAt == null || endedAt - startedAt < 60) return "";
  const mins = Math.round((endedAt - startedAt) / 60);
  if (mins >= 60) {
    const hours = Math.floor(mins / 60);
    const rem = mins % 60;
    return rem
      ? t("{hours}시간 {minutes}분", { hours, minutes: rem }, locale)
      : t("{hours}시간", { hours }, locale);
  }
  return t("{minutes}분", { minutes: mins }, locale);
};
