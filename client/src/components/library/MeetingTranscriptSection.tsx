import React, { useEffect, useRef, useState } from "react";
import { BookPlus, Check, ChevronDown, Copy, Download, FileText, Mic, Monitor, Search, X } from "lucide-react";
import { invoke } from "../../api";
import { useT } from "../../i18n";
import { annotatedSpeaker, AnnotationOperation, AnnotationState, emptyAnnotations } from "../../annotations";
import { readParts } from "../../captionParts";
import { MAX_GLOSSARY_TERMS, normalizeGlossaryKey } from "../../glossaryTransfer";
import type { Glossary, Term } from "../../MeetingContext";
import { CaptionAnnotationControls } from "../../MeetingTools";
import { SpeakerBadge, speakerTone } from "../../SpeakerBadge";
import { captionTime } from "../../speakers";
import { TranscriptDeletion } from "../../TranscriptDeletion";
import { formatShareMarkdown, formatSubtitles, sanitizeFilename, triggerTextDownload } from "../../transcriptExport";
import { Caption, captionParts, failure, MeetingDetail } from "./types";

const STOP_WORDS = new Set([
  "the", "and", "for", "that", "this", "with", "from", "have", "will", "would", "should",
  "could", "about", "after", "before", "into", "over", "under", "your", "their", "there",
  "they", "them", "been", "were", "what", "when", "where", "which", "while", "also",
]);

function extractCandidateTerms(text: string): string[] {
  const matches = text.match(/[A-Za-z][A-Za-z0-9._+-]{1,31}|[가-힣]{2,16}/g) ?? [];
  const ranked: { token: string; score: number }[] = [];
  const seen = new Set<string>();
  for (const raw of matches) {
    const token = raw.replace(/^[._+-]+|[._+-]+$/g, "");
    if (!token) continue;
    const key = normalizeGlossaryKey(token);
    if (!key || seen.has(key) || STOP_WORDS.has(key)) continue;
    seen.add(key);
    let score = 0;
    if (/^[A-Z]{2,}$/.test(token)) score += 5; // acronyms like API, RTC
    else if (/[a-z][A-Z]|[A-Z].*[A-Z]/.test(token)) score += 5; // CamelCase like GraphQL, WebRTC
    else if (/^[A-Z][a-z]/.test(token)) score += 3; // Proper nouns like Kubernetes
    else if (token.length >= 5) score += 2;
    else score += 1;
    ranked.push({ token, score });
  }
  return ranked
    .sort((a, b) => b.score - a.score)
    .slice(0, 6)
    .map((item) => item.token);
}

export interface MeetingTranscriptSectionProps {
  detail: MeetingDetail;
  active: boolean;
  busy: string | null;
  interactionBusy: boolean;
  editing: boolean;
  metadataDirty: boolean;
  templateDirty: boolean;
  playing: string;
  showTranscript: boolean;
  onToggleTranscript: () => void;
  transcriptQuery: string;
  onTranscriptQueryChange: (value: string) => void;
  transcriptSpeaker: number | null;
  onTranscriptSpeakerChange: React.Dispatch<React.SetStateAction<number | null>>;
  annotationsSaving: boolean;
  onUpdateAnnotation: (operation: AnnotationOperation) => Promise<AnnotationState>;
  sectionBusy: boolean;
  onLoadMoreCaptions: () => void;
  onSelectTimeline: (sessionId: string | undefined, source: string, startSample: number) => void;
  onQuestionBusy: (busy: boolean) => void;
  onTranscriptDeleted: (next: MeetingDetail) => void;
  onError: (message: string) => void;
}

export function MeetingTranscriptSection({
  detail,
  active,
  busy,
  interactionBusy,
  editing,
  metadataDirty,
  templateDirty,
  playing,
  showTranscript,
  onToggleTranscript,
  transcriptQuery,
  onTranscriptQueryChange,
  transcriptSpeaker,
  onTranscriptSpeakerChange,
  annotationsSaving,
  onUpdateAnnotation,
  sectionBusy,
  onLoadMoreCaptions,
  onSelectTimeline,
  onQuestionBusy,
  onTranscriptDeleted,
  onError,
}: MeetingTranscriptSectionProps) {
  const { t } = useT();
  const [copiedCaptionId, setCopiedCaptionId] = useState("");
  const [copiedAllTranscript, setCopiedAllTranscript] = useState(false);
  const [copiedShareMd, setCopiedShareMd] = useState(false);
  const [glossaryKey, setGlossaryKey] = useState("");
  const [glossaryTerm, setGlossaryTerm] = useState("");
  const [glossaryKo, setGlossaryKo] = useState("");
  const [glossaryEn, setGlossaryEn] = useState("");
  const [glossarySaving, setGlossarySaving] = useState(false);
  const [glossaryError, setGlossaryError] = useState("");
  const [glossaryAdded, setGlossaryAdded] = useState<{ key: string; term: string } | null>(null);
  const copiedCaptionTimer = useRef<number | null>(null);
  const copiedAllTimer = useRef<number | null>(null);
  const copiedShareTimer = useRef<number | null>(null);
  const glossaryAddedTimer = useRef<number | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (copiedCaptionTimer.current != null) window.clearTimeout(copiedCaptionTimer.current);
      if (copiedAllTimer.current != null) window.clearTimeout(copiedAllTimer.current);
      if (copiedShareTimer.current != null) window.clearTimeout(copiedShareTimer.current);
      if (glossaryAddedTimer.current != null) window.clearTimeout(glossaryAddedTimer.current);
    };
  }, []);

  useEffect(() => {
    setCopiedCaptionId("");
    setCopiedAllTranscript(false);
    setCopiedShareMd(false);
    setGlossaryKey("");
    setGlossaryTerm("");
    setGlossaryKo("");
    setGlossaryEn("");
    setGlossaryError("");
    setGlossaryAdded(null);
  }, [detail.id]);

  const openGlossaryAdder = (copyKey: string) => {
    if (glossaryKey === copyKey) {
      setGlossaryKey("");
      setGlossaryError("");
      return;
    }
    const selected = window.getSelection?.()?.toString().trim() ?? "";
    const prefill = selected && selected.length <= 80 && !selected.includes("\n") ? selected : "";
    setGlossaryKey(copyKey);
    setGlossaryTerm(prefill);
    setGlossaryKo("");
    setGlossaryEn("");
    setGlossaryError("");
  };

  const saveCaptionTerm = async (event: React.FormEvent, copyKey: string) => {
    event.preventDefault();
    if (glossarySaving) return;
    const term = glossaryTerm.trim().slice(0, 80);
    if (!term) return;
    setGlossarySaving(true);
    setGlossaryError("");
    try {
      const current = await invoke<Glossary>("library_request", { request: { op: "glossary" } });
      if (!mounted.current) return;
      if (!current || !Number.isInteger(current.revision) || !Array.isArray(current.entries)) {
        throw new Error(t("용어 사전 응답을 확인할 수 없습니다."));
      }
      const key = normalizeGlossaryKey(term);
      if (current.entries.some((entry) => normalizeGlossaryKey(entry.term) === key)) {
        setGlossaryError(t("이미 등록된 용어입니다."));
        return;
      }
      if (current.entries.length >= MAX_GLOSSARY_TERMS) {
        setGlossaryError(t("용어는 최대 100개까지 등록할 수 있습니다."));
        return;
      }
      const translations: Record<string, string> = {};
      if (glossaryKo.trim()) translations.ko = glossaryKo.trim().slice(0, 120);
      if (glossaryEn.trim()) translations.en = glossaryEn.trim().slice(0, 120);
      const nextEntry: Term = { term, translations, enabled: true };
      const saved = await invoke<Glossary>("library_request", {
        request: {
          op: "save_glossary",
          expected_revision: current.revision,
          entries: [...current.entries, nextEntry],
        },
      });
      if (!mounted.current) return;
      window.dispatchEvent(new CustomEvent("yeoul-glossary-updated", { detail: saved }));
      setGlossaryKey("");
      setGlossaryTerm("");
      setGlossaryKo("");
      setGlossaryEn("");
      setGlossaryAdded({ key: copyKey, term });
      if (glossaryAddedTimer.current != null) window.clearTimeout(glossaryAddedTimer.current);
      glossaryAddedTimer.current = window.setTimeout(() => {
        if (mounted.current) {
          setGlossaryAdded((prev) => (prev?.key === copyKey ? null : prev));
        }
      }, 3500);
    } catch (cause) {
      if (mounted.current) setGlossaryError(failure(cause));
    } finally {
      if (mounted.current) setGlossarySaving(false);
    }
  };

  const annotationsState: AnnotationState = detail.annotations ?? emptyAnnotations();

  const shownSpeaker = (caption: Caption) =>
    annotatedSpeaker(
      caption.key ?? caption.id,
      caption.speaker_id,
      caption.speaker_status,
      annotationsState,
      caption.parentKey,
    );

  const speakerNumbers = showTranscript
    ? [
        ...new Set(
          detail.captions
            .flatMap(captionParts)
            .map((c) => shownSpeaker(c).id)
            .filter((id): id is number => id != null),
        ),
      ]
    : [];

  const annotationCaption = (caption: Caption) => ({
    key: caption.key ?? caption.id,
    parentKey: caption.parentKey,
    number: caption.speaker_id,
    status: caption.speaker_status,
    text: caption.text,
    time: captionTime(caption.start_sample),
  });

  const highlightTranscript = (text: string) => {
    const q = transcriptQuery.trim();
    if (!q) return text;
    const lower = text.toLocaleLowerCase();
    const needle = q.toLocaleLowerCase();
    const parts: React.ReactNode[] = [];
    let from = 0;
    let index: number;
    while ((index = lower.indexOf(needle, from)) >= 0) {
      parts.push(
        text.slice(from, index),
        <mark key={index}>{text.slice(index, index + q.length)}</mark>,
      );
      from = index + q.length;
    }
    parts.push(text.slice(from));
    return parts;
  };

  async function copyArchiveCaption(caption: Caption) {
    const key = caption.key ?? caption.id;
    const speaker = shownSpeaker(caption).label;
    const body = [caption.text, caption.translation].filter(Boolean).join("\n");
    try {
      await invoke("copy_notes", {
        text: `[${captionTime(caption.start_sample)}] ${speaker}${body ? `\n${body}` : ""}`,
      });
      if (!mounted.current) return;
      setCopiedCaptionId(key);
      if (copiedCaptionTimer.current != null) window.clearTimeout(copiedCaptionTimer.current);
      copiedCaptionTimer.current = window.setTimeout(() => {
        if (mounted.current) setCopiedCaptionId((current) => (current === key ? "" : current));
      }, 1800);
    } catch (error) {
      if (mounted.current) onError(failure(error));
    }
  }

  async function copyVisibleTranscript(captions: Caption[]) {
    const blocks = captions
      .flatMap((parent) => captionParts(parent))
      .map((caption) => {
        const speaker = shownSpeaker(caption).label;
        const body = [caption.text, caption.translation].filter(Boolean).join("\n");
        return `[${captionTime(caption.start_sample)}] ${speaker}${body ? `\n${body}` : ""}`;
      })
      .filter(Boolean);
    if (!blocks.length) return;
    try {
      await invoke("copy_notes", { text: blocks.join("\n\n") });
      if (!mounted.current) return;
      setCopiedAllTranscript(true);
      if (copiedAllTimer.current != null) window.clearTimeout(copiedAllTimer.current);
      copiedAllTimer.current = window.setTimeout(() => {
        if (mounted.current) setCopiedAllTranscript(false);
      }, 1800);
    } catch (error) {
      if (mounted.current) onError(failure(error));
    }
  }

  async function copyShareMarkdown(captions: Caption[]) {
    if (!captions.length) return;
    const text = formatShareMarkdown(detail.title, captions, (c) => shownSpeaker(c).label);
    try {
      await invoke("copy_notes", { text });
      if (!mounted.current) return;
      setCopiedShareMd(true);
      if (copiedShareTimer.current != null) window.clearTimeout(copiedShareTimer.current);
      copiedShareTimer.current = window.setTimeout(() => {
        if (mounted.current) setCopiedShareMd(false);
      }, 1800);
    } catch (error) {
      if (mounted.current) onError(failure(error));
    }
  }

  function downloadSubtitles(captions: Caption[], format: "srt" | "vtt") {
    if (!captions.length) return;
    const content = formatSubtitles(captions, (c) => shownSpeaker(c).label, format);
    const base = sanitizeFilename(detail.title || detail.id);
    const mime = format === "srt" ? "application/x-subrip;charset=utf-8" : "text/vtt;charset=utf-8";
    triggerTextDownload(`${base}.${format}`, content, mime);
  }

  const needle = transcriptQuery.trim().toLocaleLowerCase();
  const matchedCaptions =
    showTranscript && (needle || transcriptSpeaker !== null)
      ? detail.captions.filter((parent) => {
          const parts = captionParts(parent);
          const matchesSpeaker =
            transcriptSpeaker === null ||
            parts.some((c) => shownSpeaker(c).id === transcriptSpeaker);
          const matchesText =
            !needle ||
            parts.some((c) =>
              `${c.text} ${c.translation ?? ""} ${shownSpeaker(c).label}`
                .toLocaleLowerCase()
                .includes(needle),
            ) ||
            `${parent.text} ${parent.translation ?? ""}`.toLocaleLowerCase().includes(needle);
          return matchesSpeaker && matchesText;
        })
      : detail.captions;

  const captionTotal = detail.page_state?.totals.captions ?? detail.captions.length;

  return (
    <>
      <div className="library-transcript-heading">
        <button
          title={t("원문 전사")}
          aria-label={
            showTranscript
              ? t("원문 전사 접기 ({count})", { count: captionTotal })
              : t("원문 전사 보기 ({count})", { count: captionTotal })
          }
          aria-expanded={showTranscript}
          onClick={onToggleTranscript}
        >
          <FileText size={20} aria-hidden="true" />
          <span>{t("원문 전사")}</span>
          <span className="disclosure-count" aria-hidden="true">
            {detail.captions.length}
          </span>
          <ChevronDown size={16} aria-hidden="true" />
        </button>
      </div>
      {showTranscript && (
        <div className="library-transcript">
          {detail.captions.length > 0 && (
            <div className="transcript-filter-stack">
              <div className="transcript-filter-row">
                <div
                  className="transcript-inline-filter"
                  role="search"
                  aria-label={t("회의 전사 검색")}
                >
                  <Search size={14} aria-hidden="true" />
                  <input
                    aria-label={t("이 회의 전사 검색")}
                    title={t("이 회의 전사 검색 · ⌘F")}
                    placeholder={t("전사 내용 검색…")}
                    value={transcriptQuery}
                    onChange={(event) => onTranscriptQueryChange(event.target.value)}
                    onKeyDown={(event) => {
                      if (
                        event.key === "Escape" &&
                        !event.nativeEvent.isComposing &&
                        transcriptQuery
                      ) {
                        event.preventDefault();
                        event.stopPropagation();
                        onTranscriptQueryChange("");
                      }
                    }}
                  />
                  {(transcriptQuery || transcriptSpeaker !== null) && (
                    <>
                      <span className="transcript-filter-count" role="status">
                        {matchedCaptions.length} / {detail.captions.length}
                      </span>
                      {transcriptQuery && (
                        <button
                          type="button"
                          className="transcript-filter-clear"
                          aria-label={t("전사 검색어 지우기")}
                          title={t("지우기")}
                          onClick={() => onTranscriptQueryChange("")}
                        >
                          <X size={14} aria-hidden="true" />
                        </button>
                      )}
                    </>
                  )}
                </div>
                <button
                  type="button"
                  className="transcript-copy-all"
                  data-copied={copiedAllTranscript ? "true" : undefined}
                  aria-label={
                    copiedAllTranscript ? t("표시된 전사 복사됨") : t("표시된 전사 복사")
                  }
                  title={copiedAllTranscript ? t("복사됨") : t("표시된 전사 복사")}
                  disabled={!matchedCaptions.length}
                  onClick={() => void copyVisibleTranscript(matchedCaptions)}
                >
                  {copiedAllTranscript ? (
                    <Check size={15} aria-hidden="true" />
                  ) : (
                    <Copy size={15} aria-hidden="true" />
                  )}
                  <span>{copiedAllTranscript ? t("복사됨") : t("전사 복사")}</span>
                </button>
                <button
                  type="button"
                  className="transcript-copy-all"
                  data-copied={copiedShareMd ? "true" : undefined}
                  aria-label={
                    copiedShareMd ? t("공유용 Markdown 복사됨") : t("Notion·Slack용 Markdown 복사")
                  }
                  title={t("화자·타임스탬프 Markdown 복사 (Notion·Slack용)")}
                  disabled={!matchedCaptions.length}
                  onClick={() => void copyShareMarkdown(matchedCaptions)}
                >
                  {copiedShareMd ? (
                    <Check size={15} aria-hidden="true" />
                  ) : (
                    <FileText size={15} aria-hidden="true" />
                  )}
                  <span>{copiedShareMd ? t("MD 복사됨") : t("공유용 MD")}</span>
                </button>
                <button
                  type="button"
                  className="transcript-copy-all transcript-subtitle-download"
                  aria-label={t("SRT 자막 파일 저장")}
                  title={t("표시된 전사를 .srt 자막 파일로 저장")}
                  disabled={!matchedCaptions.length}
                  onClick={() => downloadSubtitles(matchedCaptions, "srt")}
                >
                  <Download size={14} aria-hidden="true" />
                  <span>SRT</span>
                </button>
                <button
                  type="button"
                  className="transcript-copy-all transcript-subtitle-download"
                  aria-label={t("VTT 자막 파일 저장")}
                  title={t("표시된 전사를 .vtt 웹 자막 파일로 저장")}
                  disabled={!matchedCaptions.length}
                  onClick={() => downloadSubtitles(matchedCaptions, "vtt")}
                >
                  <Download size={14} aria-hidden="true" />
                  <span>VTT</span>
                </button>
              </div>
              {speakerNumbers.length > 1 && (
                <div
                  className="transcript-speaker-pills"
                  role="group"
                  aria-label={t("전사 화자 필터")}
                >
                  <button
                    type="button"
                    aria-pressed={transcriptSpeaker === null}
                    onClick={() => onTranscriptSpeakerChange(null)}
                  >
                    {t("전체")}
                  </button>
                  {speakerNumbers.map((id) => (
                    <button
                      key={id}
                      type="button"
                      data-speaker-tone={speakerTone(id)}
                      aria-pressed={transcriptSpeaker === id}
                      onClick={() =>
                        onTranscriptSpeakerChange((current) => (current === id ? null : id))
                      }
                    >
                      {annotatedSpeaker("", id, "matched", annotationsState).label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
          <TranscriptDeletion
            meeting={detail}
            visibleIds={matchedCaptions.map((c) => c.id)}
            disabled={
              active ||
              Boolean(busy) ||
              interactionBusy ||
              editing ||
              metadataDirty ||
              templateDirty ||
              annotationsSaving ||
              detail.status === "recording" ||
              detail.trashed_at != null
            }
            onBusy={onQuestionBusy}
            onDeleted={onTranscriptDeleted}
          >
            {(selection) =>
              matchedCaptions.length === 0 && (needle || transcriptSpeaker !== null) ? (
                <div className="transcript-filter-empty">
                  <p className="library-help">{t("일치하는 전사가 없습니다.")}</p>
                  <button
                    type="button"
                    className="library-empty-reset"
                    onClick={() => {
                      onTranscriptQueryChange("");
                      onTranscriptSpeakerChange(null);
                    }}
                  >
                    {t("전사 검색 초기화")}
                  </button>
                </div>
              ) : (
                <>
                  {matchedCaptions.map((parent) => (
                    <section
                      className={`library-caption${playing === parent.id ? " timeline-playing" : ""}`}
                      aria-current={playing === parent.id ? "true" : undefined}
                      key={parent.id}
                      data-caption-id={parent.id}
                      tabIndex={-1}
                      aria-label={t("자막 {id}", { id: parent.id })}
                    >
                      {captionParts(parent).map((caption) => {
                        const copyKey = caption.key ?? caption.id;
                        const isCopied = copiedCaptionId === copyKey;
                        const speaker = shownSpeaker(caption);
                        const time = captionTime(caption.start_sample);
                        return (
                          <div
                            className="library-caption-part"
                            data-speaker-tone={speakerTone(speaker.id)}
                            key={copyKey}
                          >
                            <div className="archive-caption-header">
                              <div className="archive-caption-heading">
                                {selection && (caption.partIndex ?? 0) === 0 && (
                                  <label className="caption-delete-selection">
                                    <input
                                      type="checkbox"
                                      aria-label={t("{time} {text} 삭제 선택", {
                                        time: captionTime(parent.start_sample),
                                        text: parent.text,
                                      })}
                                      checked={selection.ids.has(caption.id)}
                                      disabled={selection.disabled}
                                      onChange={() => selection.toggle(caption.id)}
                                    />
                                  </label>
                                )}
                                <SpeakerBadge
                                  speaker={speaker}
                                  provisional={caption.speaker_status === "provisional"}
                                />
                                <span
                                  role="img"
                                  title={
                                    caption.source === "mic" ? t("마이크") : t("시스템 오디오")
                                  }
                                  aria-label={
                                    caption.source === "mic" ? t("마이크") : t("시스템 오디오")
                                  }
                                >
                                  {caption.source === "mic" ? (
                                    <Mic size={16} aria-hidden="true" />
                                  ) : (
                                    <Monitor size={16} aria-hidden="true" />
                                  )}
                                </span>
                                <button
                                  className="archive-timestamp-play"
                                  aria-label={t("{time} 자막 구간 재생", { time })}
                                  title={t("이 구간 음성 재생")}
                                  disabled={
                                    active ||
                                    detail.status === "recording" ||
                                    detail.trashed_at != null
                                  }
                                  onClick={() =>
                                    onSelectTimeline(
                                      caption.session_id,
                                      caption.source,
                                      caption.start_sample,
                                    )
                                  }
                                >
                                  {time}
                                </button>
                                <span className="sr-only">
                                  [{caption.id}] {caption.language}
                                  {speaker.corrected ? t(" · 화자 수정됨") : ""}
                                </span>
                              </div>
                              {!selection && (
                                <div className="archive-caption-actions">
                                  <button
                                    type="button"
                                    className="archive-caption-copy"
                                    data-copied={isCopied ? "true" : undefined}
                                    aria-label={
                                      isCopied
                                        ? t("{time} 자막 복사됨", { time })
                                        : t("{time} 자막 복사", { time })
                                    }
                                    title={isCopied ? t("복사됨") : t("이 자막 복사")}
                                    onClick={() => void copyArchiveCaption(caption)}
                                  >
                                    {isCopied ? (
                                      <Check size={14} aria-hidden="true" />
                                    ) : (
                                      <Copy size={14} aria-hidden="true" />
                                    )}
                                  </button>
                                  <button
                                    type="button"
                                    className="archive-caption-glossary"
                                    aria-label={t("{time} 자막에서 용어 추가", { time })}
                                    title={t("용어 사전에 추가")}
                                    aria-expanded={glossaryKey === copyKey}
                                    disabled={
                                      glossarySaving ||
                                      Boolean(busy) ||
                                      interactionBusy ||
                                      detail.trashed_at != null
                                    }
                                    onClick={() => openGlossaryAdder(copyKey)}
                                  >
                                    <BookPlus size={14} aria-hidden="true" />
                                  </button>
                                  <CaptionAnnotationControls
                                    caption={annotationCaption(caption)}
                                    state={annotationsState}
                                    numbers={speakerNumbers}
                                    update={onUpdateAnnotation}
                                    disabled={
                                      annotationsSaving ||
                                      Boolean(busy) ||
                                      interactionBusy ||
                                      detail.trashed_at != null
                                    }
                                  />
                                </div>
                              )}
                            </div>
                            <p lang={caption.language}>{highlightTranscript(caption.text)}</p>
                            {caption.translation && (
                              <p className="library-translation" lang={caption.target_language}>
                                {highlightTranscript(caption.translation)}
                              </p>
                            )}
                            {glossaryAdded?.key === copyKey && (
                              <p className="caption-glossary-saved" role="status">
                                <Check size={14} aria-hidden="true" />
                                <span>{t("‘{term}’ 용어 사전에 추가했습니다.", { term: glossaryAdded.term })}</span>
                              </p>
                            )}
                            {glossaryKey === copyKey && (
                              <form
                                className="caption-glossary-form"
                                aria-label={t("자막에서 용어 사전 등록")}
                                onSubmit={(event) => void saveCaptionTerm(event, copyKey)}
                              >
                                {(() => {
                                  const suggestions = extractCandidateTerms(caption.text);
                                  return suggestions.length > 0 ? (
                                    <div className="caption-glossary-chips" role="group" aria-label={t("자막 단어 빠른 선택")}>
                                      {suggestions.map((word) => (
                                        <button
                                          key={word}
                                          type="button"
                                          onClick={() => {
                                            setGlossaryTerm(word);
                                            if (glossaryError) setGlossaryError("");
                                          }}
                                        >
                                          {word}
                                        </button>
                                      ))}
                                    </div>
                                  ) : null;
                                })()}
                                <div className="caption-glossary-fields">
                                  <input
                                    aria-label={t("등록할 용어 기본 표기")}
                                    placeholder={t("기본 표기 (예: WebRTC)")}
                                    maxLength={80}
                                    value={glossaryTerm}
                                    disabled={glossarySaving}
                                    onChange={(event) => {
                                      setGlossaryTerm(event.target.value);
                                      if (glossaryError) setGlossaryError("");
                                    }}
                                  />
                                  <input
                                    aria-label={t("등록할 용어 한국어 표기")}
                                    placeholder={t("한국어 표기 (선택)")}
                                    maxLength={120}
                                    value={glossaryKo}
                                    disabled={glossarySaving}
                                    onChange={(event) => setGlossaryKo(event.target.value)}
                                  />
                                  <input
                                    aria-label={t("등록할 용어 영어 표기")}
                                    placeholder={t("영어 표기 (선택)")}
                                    maxLength={120}
                                    value={glossaryEn}
                                    disabled={glossarySaving}
                                    onChange={(event) => setGlossaryEn(event.target.value)}
                                  />
                                </div>
                                {glossaryError && <p className="form-error" role="alert">{glossaryError}</p>}
                                <div className="caption-glossary-actions">
                                  <button
                                    type="button"
                                    disabled={glossarySaving}
                                    onClick={() => {
                                      setGlossaryKey("");
                                      setGlossaryError("");
                                    }}
                                  >
                                    {t("취소")}
                                  </button>
                                  <button
                                    type="submit"
                                    className="library-primary"
                                    disabled={glossarySaving || !glossaryTerm.trim()}
                                  >
                                    {glossarySaving ? t("저장 중…") : t("용어 사전에 저장")}
                                  </button>
                                </div>
                              </form>
                            )}
                          </div>
                        );
                      })}
                      {readParts(
                        parent.parts,
                        parent.text,
                        parent.start_sample,
                        parent.end_sample,
                      )[0]?.translation_scope === "caption" &&
                        parent.translation && (
                          <div className="shared-translation">
                            <span>{t("문장 전체 번역 · 원문별 화자는 위에서 확인")}</span>
                            <p className="library-translation" lang={parent.target_language}>
                              {highlightTranscript(parent.translation)}
                            </p>
                          </div>
                        )}
                    </section>
                  ))}
                </>
              )
            }
          </TranscriptDeletion>
          {detail.page_state?.cursors.captions && (
            <div className="archive-page-controls">
              <button
                disabled={sectionBusy}
                onClick={onLoadMoreCaptions}
                aria-label={t("원문 전사 더 불러오기")}
              >
                <ChevronDown size={18} aria-hidden="true" />
                {t("더 보기")}
              </button>
            </div>
          )}
        </div>
      )}
    </>
  );
}
