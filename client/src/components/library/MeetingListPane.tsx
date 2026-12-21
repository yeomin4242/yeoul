import React from "react";
import {
  ChevronDown,
  ChevronRight,
  Clock,
  FileText,
  FileX2,
  Folder,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  Search,
  Star,
  Trash2,
  TriangleAlert,
  X,
} from "lucide-react";
import { ArchiveFilters, Catalog, LibraryFilters, SearchMatch } from "../../ArchiveControls";
import { useT } from "../../i18n";
import { MeetingQuestions, QuestionSource } from "../../MeetingQuestions";
import { compactDate, formatDate, meetingDuration, MeetingSummary, statusLabel } from "./types";

function MeetingState({ meeting }: { meeting: MeetingSummary }) {
  const { t } = useT();
  const automatic = meeting.auto_notes?.state;
  const pending = automatic && ["awaiting", "queued", "running"].includes(automatic);
  const message = automatic
    ? {
        off: "",
        awaiting: t("종료 후 자동 정리 예정"),
        queued: t("자동 정리 대기"),
        running: t("자동 정리 중"),
        completed: t("자동 정리 완료"),
        failed: t("자동 정리 실패 · 재시도 가능"),
        cancelled: t("자동 정리 취소됨"),
        skipped: t("자동 정리 건너뜀"),
      }[automatic]
    : "";
  const label = [
    meeting.notes
      ? t("회의록 있음")
      : meeting.caption_count
        ? t("전사 저장됨")
        : t("저장된 전사 없음"),
    message,
    meeting.status !== "completed" ? statusLabel[meeting.status] : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const warning =
    meeting.status === "interrupted" || automatic === "failed" || automatic === "skipped";
  return (
    <span className="library-meeting-state" title={label}>
      {warning ? (
        <TriangleAlert size={16} aria-hidden="true" />
      ) : meeting.status === "recording" ? (
        <span className="status-dot" aria-hidden="true" />
      ) : pending ? (
        automatic === "running" ? (
          <LoaderCircle size={16} className="busy-icon" aria-hidden="true" />
        ) : (
          <Clock size={16} aria-hidden="true" />
        )
      ) : meeting.caption_count || meeting.notes ? (
        <FileText size={16} aria-hidden="true" />
      ) : (
        <FileX2 size={16} aria-hidden="true" />
      )}
      <span aria-hidden="true">
        {warning
          ? t("확인 필요")
          : meeting.status === "recording"
            ? t("기록 중")
            : pending
              ? t("정리 중")
              : meeting.notes
                ? t("회의록")
                : meeting.caption_count
                  ? t("전사")
                  : t("전사 없음")}
      </span>
      <span className="sr-only">{label}</span>
    </span>
  );
}

export interface MeetingListPaneProps {
  active: boolean;
  backupBusy: boolean;
  interactionBusy: boolean;
  loading: boolean;
  query: string;
  onQueryChange: (value: string) => void;
  onRefresh: () => void;
  collectionNotice: string;
  onCollectionNotice: (notice: string) => void;
  undoTrash: { id: string; title: string } | null;
  rowBusy: string | null;
  rowError: string;
  filters: LibraryFilters;
  onFiltersChange: (value: LibraryFilters) => void;
  catalog: Catalog;
  questionSelectionOpen: boolean;
  questionScope: { id: string; title: string }[];
  onQuestionScopeChange: React.Dispatch<React.SetStateAction<{ id: string; title: string }[]>>;
  sourceEpoch: number;
  onQuestionBusy: (busy: boolean) => void;
  listError: string;
  meetings: MeetingSummary[];
  listPage: { cursor: string | null; version: string; total: number };
  listMoreBusy: boolean;
  listMoreError: string;
  onMoreMeetings: () => void;
  onOpenMeeting: (id: string, match?: SearchMatch) => void;
  onQuickAction: (
    meeting: { id: string; title: string; favorite?: boolean },
    kind: "favorite" | "trash" | "restore",
  ) => void;
}

export function MeetingListPane({
  active,
  backupBusy,
  interactionBusy,
  loading,
  query,
  onQueryChange,
  onRefresh,
  collectionNotice,
  onCollectionNotice,
  undoTrash,
  rowBusy,
  rowError,
  filters,
  onFiltersChange,
  catalog,
  questionSelectionOpen,
  questionScope,
  onQuestionScopeChange,
  sourceEpoch,
  onQuestionBusy,
  listError,
  meetings,
  listPage,
  listMoreBusy,
  listMoreError,
  onMoreMeetings,
  onOpenMeeting,
  onQuickAction,
}: MeetingListPaneProps) {
  const { t, locale } = useT();
  const hasActiveSearchOrFilter =
    query.trim() ||
    Object.entries(filters).some(
      ([k, v]) => k !== "trash" && k !== "sort" && (v === "" ? k === "folder" : Boolean(v)),
    );

  return (
    <>
      <div className="library-find">
        <div className="library-search" inert={backupBusy}>
          <Search size={15} aria-hidden="true" />
          <input
            aria-label={t("회의록 검색")}
            placeholder={t("제목·회의록·전사 검색")}
            title={t("제목·회의록·전사 검색 · ⌘F")}
            value={query}
            disabled={interactionBusy}
            onChange={(event) => onQueryChange(event.target.value)}
          />
          {query && (
            <button
              type="button"
              className="library-search-clear"
              aria-label={t("검색어 지우기")}
              title={t("검색어 지우기")}
              disabled={interactionBusy}
              onClick={() => onQueryChange("")}
            >
              <X size={15} aria-hidden="true" />
            </button>
          )}
          <button aria-label={t("회의록 새로고침")} onClick={onRefresh} disabled={loading}>
            <RefreshCw size={15} />
          </button>
        </div>
        {collectionNotice && (
          <div className="archive-notice">
            <p role="status">{collectionNotice}</p>
            {undoTrash && (
              <button
                disabled={!!rowBusy || interactionBusy}
                onClick={() => void onQuickAction(undoTrash, "restore")}
              >
                <RotateCcw size={16} aria-hidden="true" />
                {t("되돌리기")}
              </button>
            )}
          </div>
        )}
        {rowError && (
          <p className="library-error" role="alert">
            {rowError}
          </p>
        )}
        <fieldset className="question-filter-guard" inert={backupBusy} disabled={interactionBusy}>
          <ArchiveFilters value={filters} onChange={onFiltersChange} catalog={catalog} />
        </fieldset>
      </div>
      <div className="library-scroll" inert={backupBusy} aria-busy={loading}>
        <details
          className="collection-questions"
          open={questionSelectionOpen}
          onClick={(event) => {
            if (interactionBusy && (event.target as HTMLElement).closest("summary")) {
              event.preventDefault();
            }
          }}
        >
          <summary hidden>{t("선택한 회의에 질문")}</summary>
          {questionScope.length > 0 && (
            <div className="question-scope-list">
              {questionScope.map((m) => (
                <button
                  key={m.id}
                  disabled={interactionBusy}
                  aria-label={t("{title} 질문 범위에서 제외", { title: m.title })}
                  onClick={() => onQuestionScopeChange((old) => old.filter((v) => v.id !== m.id))}
                >
                  {m.title} ×
                </button>
              ))}
            </div>
          )}
          <MeetingQuestions
            sourceEpoch={sourceEpoch}
            meetings={questionScope}
            disabled={active || backupBusy || questionScope.length === 0}
            onBusy={onQuestionBusy}
            onReference={(source: QuestionSource) =>
              onOpenMeeting(source.meeting_id, {
                kind:
                  source.kind === "personal_note"
                    ? "memo"
                    : source.kind === "screen"
                      ? "screen"
                      : "transcript",
                snippet: source.quote,
                ...(source.kind !== "personal_note" ? { reference: source.reference } : {}),
              })
            }
          />
        </details>
        {listError ? (
          <div className="library-error" role="alert">
            <p>{listError}</p>
            <button onClick={onRefresh}>{t("다시 불러오기")}</button>
          </div>
        ) : loading ? (
          <p className="library-empty" role="status">
            {t("회의 기록을 불러오는 중…")}
          </p>
        ) : meetings.length === 0 ? (
          <div className="library-empty">
            <FileText size={26} />
            <p>
              {filters.trash
                ? t("휴지통이 비었습니다.")
                : hasActiveSearchOrFilter
                  ? t("조건에 맞는 회의가 없습니다.")
                  : t("저장된 회의가 없습니다.")}
            </p>
            {!filters.trash && hasActiveSearchOrFilter && (
              <button
                type="button"
                className="library-empty-reset"
                disabled={interactionBusy}
                onClick={() => {
                  onQueryChange("");
                  onFiltersChange(filters.sort ? { sort: filters.sort } : {});
                }}
              >
                {t("검색·필터 초기화")}
              </button>
            )}
          </div>
        ) : (
          <ul className="library-list">
            {meetings.map((meeting) => (
              <li key={meeting.id} className="question-select-row" data-meeting-id={meeting.id}>
                <label className="question-select" hidden={!questionSelectionOpen}>
                  <input
                    type="checkbox"
                    aria-label={t("질문 범위에 {title} 포함", { title: meeting.title })}
                    checked={questionScope.some((m) => m.id === meeting.id)}
                    disabled={
                      interactionBusy || Boolean(filters.trash) || meeting.status === "recording"
                    }
                    onChange={(event) => {
                      if (event.target.checked) {
                        if (questionScope.length >= 20) {
                          onCollectionNotice(t("질문 범위는 최대 20개 회의입니다."));
                          return;
                        }
                        onQuestionScopeChange((old) => [
                          ...old,
                          { id: meeting.id, title: meeting.title },
                        ]);
                      } else {
                        onQuestionScopeChange((old) => old.filter((m) => m.id !== meeting.id));
                      }
                    }}
                  />
                  <span className="sr-only">{t("질문 범위")}</span>
                </label>
                <button
                  className="library-open-meeting"
                  disabled={interactionBusy}
                  onClick={() => onOpenMeeting(meeting.id, meeting.match)}
                >
                  <span className="library-item-content">
                    <span className="library-item-heading">
                      <span className="library-meeting-title" id={`meeting-title-${meeting.id}`}>
                        {meeting.title || t("제목 없는 회의")}
                      </span>
                      <MeetingState meeting={meeting} />
                    </span>
                    <span className="library-item-meta library-meta">
                      <span>
                        <time
                          dateTime={new Date(meeting.started_at * 1000).toISOString()}
                          title={formatDate(meeting.started_at, locale)}
                        >
                          <span aria-hidden="true">{compactDate(meeting.started_at)}</span>
                          <span className="sr-only">{formatDate(meeting.started_at, locale)}</span>
                        </time>
                        {meetingDuration(meeting.started_at, meeting.ended_at, locale) && (
                          <span> · {meetingDuration(meeting.started_at, meeting.ended_at, locale)}</span>
                        )}
                        <span> · {t("자막 {count}개", { count: meeting.caption_count })}</span>
                      </span>
                      {meeting.folder && (
                        <span className="library-folder">
                          <Folder size={14} aria-hidden="true" />
                          {meeting.folder}
                        </span>
                      )}
                    </span>
                    {meeting.tags?.length ? (
                      <span
                        className="library-meta library-item-tags"
                        title={meeting.tags.map((tag) => `#${tag}`).join(" · ")}
                      >
                        {meeting.tags.slice(0, 2).map((tag) => (
                          <span key={tag}>#{tag}</span>
                        ))}
                        {meeting.tags.length > 2 && (
                          <span aria-label={meeting.tags.slice(2).map((tag) => `#${tag}`).join(" · ")}>
                            +{meeting.tags.length - 2}
                          </span>
                        )}
                      </span>
                    ) : null}
                    {meeting.match && meeting.match.snippet.trim() !== meeting.title.trim() && (
                      <span className="search-snippet">{meeting.match.snippet}</span>
                    )}
                    {meeting.auto_notes &&
                      ["failed", "skipped"].includes(meeting.auto_notes.state) && (
                        <span className="sr-only">
                          {meeting.auto_notes.state === "failed"
                            ? t("정리 실패")
                            : t("정리 건너뜀")}
                        </span>
                      )}
                  </span>
                  <ChevronRight className="library-item-chevron" size={16} aria-hidden="true" />
                </button>
                <div
                  className="library-row-actions"
                  role="group"
                  aria-label={t("회의 빠른 작업")}
                  aria-describedby={`meeting-title-${meeting.id}`}
                >
                  {!filters.trash && (
                    <button
                      aria-label={meeting.favorite ? t("즐겨찾기 해제") : t("즐겨찾기 추가")}
                      aria-describedby={`meeting-title-${meeting.id}`}
                      title={meeting.favorite ? t("즐겨찾기 해제") : t("즐겨찾기 추가")}
                      aria-pressed={Boolean(meeting.favorite)}
                      disabled={!!rowBusy || interactionBusy}
                      onClick={() => void onQuickAction(meeting, "favorite")}
                    >
                      <Star
                        size={18}
                        fill={meeting.favorite ? "currentColor" : "none"}
                        aria-hidden="true"
                      />
                    </button>
                  )}
                  <button
                    aria-label={
                      filters.trash ? t("목록에서 회의 복원") : t("목록에서 휴지통으로 이동")
                    }
                    aria-describedby={`meeting-title-${meeting.id}`}
                    title={filters.trash ? t("회의 복원") : t("휴지통으로 이동")}
                    disabled={!!rowBusy || interactionBusy || meeting.status === "recording"}
                    onClick={() => void onQuickAction(meeting, filters.trash ? "restore" : "trash")}
                  >
                    {rowBusy === meeting.id ? (
                      <LoaderCircle size={18} className="busy-icon" aria-hidden="true" />
                    ) : filters.trash ? (
                      <RotateCcw size={18} aria-hidden="true" />
                    ) : (
                      <Trash2 size={18} aria-hidden="true" />
                    )}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {listPage.cursor && !loading && (
          <div className="archive-page-controls">
            <button
              disabled={listMoreBusy || interactionBusy}
              onClick={() => void onMoreMeetings()}
              aria-label={t("회의 더 불러오기")}
            >
              {listMoreBusy ? (
                <LoaderCircle className="busy-icon" size={18} aria-hidden="true" />
              ) : (
                <ChevronDown size={18} aria-hidden="true" />
              )}
              <span>{listMoreBusy ? t("불러오는 중…") : t("더 보기")}</span>
              <span className="sr-only">
                {meetings.length} / {listPage.total}
              </span>
            </button>
          </div>
        )}
        {listMoreError && <p role="alert">{listMoreError}</p>}
      </div>
    </>
  );
}
