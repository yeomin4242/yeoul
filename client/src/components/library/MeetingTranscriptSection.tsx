import React, { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Copy, FileText, Mic, Monitor, Search, X } from "lucide-react";
import { invoke } from "../../api";
import { useT } from "../../i18n";
import { annotatedSpeaker, AnnotationOperation, AnnotationState, emptyAnnotations } from "../../annotations";
import { readParts } from "../../captionParts";
import { CaptionAnnotationControls } from "../../MeetingTools";
import { SpeakerBadge, speakerTone } from "../../SpeakerBadge";
import { captionTime } from "../../speakers";
import { TranscriptDeletion } from "../../TranscriptDeletion";
import { Caption, captionParts, failure, MeetingDetail } from "./types";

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
  const copiedCaptionTimer = useRef<number | null>(null);
  const copiedAllTimer = useRef<number | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (copiedCaptionTimer.current != null) window.clearTimeout(copiedCaptionTimer.current);
      if (copiedAllTimer.current != null) window.clearTimeout(copiedAllTimer.current);
    };
  }, []);

  useEffect(() => {
    setCopiedCaptionId("");
    setCopiedAllTranscript(false);
  }, [detail.id]);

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
