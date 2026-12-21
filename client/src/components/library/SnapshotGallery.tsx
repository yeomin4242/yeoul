import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Image, Info, LoaderCircle, Monitor, X } from "lucide-react";
import { ScreenImage } from "../../ScreenImage";
import { t as translate, useT } from "../../i18n";
import { HelpDisclosure } from "../../ui/HelpDisclosure";
import {
  failure,
  formatDate,
  MeetingSnapshot,
  rawRequest,
  SnapshotImage,
} from "./types";

const elapsed = (ms: number) => {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  const hrs = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = seconds % 60;
  return hrs > 0
    ? `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`
    : `${mins}:${String(secs).padStart(2, "0")}`;
};

export function TimelineScreen({
  meetingId,
  screen,
  onExpand,
}: {
  meetingId: string;
  screen: MeetingSnapshot;
  onExpand: () => void;
}) {
  const { t } = useT();
  const [image, setImage] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    void rawRequest<SnapshotImage>({
      op: "get_snapshot",
      meeting_id: meetingId,
      snapshot_id: screen.id,
      thumbnail: true,
    })
      .then((value) => {
        if (alive && value.id === screen.id) setImage(value.jpeg_base64);
      })
      .catch(() => {
        if (alive) setError(translate("연결된 화면을 사용할 수 없습니다."));
      });
    return () => {
      alive = false;
    };
  }, [meetingId, screen.id]);
  return error ? (
    <p role="status">{error}</p>
  ) : image ? (
    <div className="timeline-screen">
      <img
        src={`data:image/jpeg;base64,${image}`}
        alt={t("{app} 선택 구간 화면 미리보기", { app: screen.app_name })}
        onError={() => setError(t("연결된 화면을 사용할 수 없습니다."))}
      />
      <button onClick={onExpand}>{t("화면 크게 보기")}</button>
    </div>
  ) : (
    <p role="status">{t("화면 불러오는 중…")}</p>
  );
}

function SnapshotThumbnail({
  item,
  load,
  value,
}: {
  item: MeetingSnapshot;
  load: (id: string) => void;
  value?: string;
}) {
  const { t } = useT();
  const element = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!element.current) return;
    if (typeof IntersectionObserver === "undefined") {
      load(item.id);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          load(item.id);
          observer.disconnect();
        }
      },
      { rootMargin: "100px" },
    );
    observer.observe(element.current);
    return () => observer.disconnect();
  }, [item.id, load]);
  return (
    <span className="snapshot-thumbnail" ref={element}>
      {value ? (
        <img
          src={`data:image/jpeg;base64,${value}`}
          alt={t("{time} {app} 캡처 미리보기", {
            time: elapsed(item.elapsed_ms),
            app: item.app_name,
          })}
          loading="lazy"
        />
      ) : (
        <span aria-hidden="true">
          <Image size={24} />
        </span>
      )}
    </span>
  );
}

export function SnapshotGallery({
  total,
  meetingId,
  snapshots,
  active,
  busy,
  reference,
  onDeleted,
}: {
  total?: number;
  meetingId: string;
  snapshots: MeetingSnapshot[];
  active: boolean;
  busy: boolean;
  reference: { id: string; sequence: number } | null;
  onDeleted: (id: string) => void;
}) {
  const { t, locale } = useT();
  const [page, setPage] = useState(0);
  const [cache, setCache] = useState<Record<string, string>>({});
  const [viewer, setViewer] = useState<SnapshotImage | null>(null);
  const [loading, setLoading] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [failedImage, setFailedImage] = useState<string | null>(null);
  const deletingRef = useRef(false);
  const galleryRoot = useRef<HTMLElement>(null);
  const viewerRoot = useRef<HTMLDivElement>(null);
  const viewerClose = useRef<HTMLButtonElement>(null);
  const imageOpener = useRef<HTMLElement | null>(null);
  const requestFocus = useRef<HTMLElement | null>(null);
  const mayFocusImage = useRef(false);
  const alive = useRef(true);
  const epoch = useRef(0);
  const inflight = useRef(new Set<string>());
  const cached = useRef(new Map<string, string>());
  const latestItems = useRef(snapshots);
  latestItems.current = snapshots;
  const pageIds = useRef(new Set<string>());
  pageIds.current = new Set(snapshots.slice(page * 12, page * 12 + 12).map((item) => item.id));

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      epoch.current++;
      cached.current.clear();
      inflight.current.clear();
    };
  }, []);

  const loadThumbnail = React.useCallback(
    (id: string) => {
      if (inflight.current.has(id) || cached.current.has(id)) return;
      inflight.current.add(id);
      void rawRequest<SnapshotImage>({
        op: "get_snapshot",
        meeting_id: meetingId,
        snapshot_id: id,
        thumbnail: true,
      })
        .then((result) => {
          if (
            !alive.current ||
            !pageIds.current.has(id) ||
            !latestItems.current.some((item) => item.id === id)
          ) {
            return;
          }
          cached.current.set(id, result.jpeg_base64);
          while (cached.current.size > 12) cached.current.delete(cached.current.keys().next().value!);
          setCache(Object.fromEntries(cached.current));
        })
        .catch(() => {
          if (alive.current && pageIds.current.has(id)) {
            setError(translate("화면 미리보기를 불러오지 못했습니다."));
          }
        })
        .finally(() => inflight.current.delete(id));
    },
    [meetingId],
  );

  useEffect(() => {
    const moved = (event: FocusEvent | PointerEvent) => {
      if (event.target !== requestFocus.current) mayFocusImage.current = false;
    };
    document.addEventListener("focusin", moved);
    document.addEventListener("pointerdown", moved);
    return () => {
      document.removeEventListener("focusin", moved);
      document.removeEventListener("pointerdown", moved);
    };
  }, []);

  async function open(id: string, retry = false) {
    if (deletingRef.current) return;
    const sequence = ++epoch.current;
    if (!retry) imageOpener.current = document.activeElement as HTMLElement | null;
    requestFocus.current = document.activeElement as HTMLElement | null;
    mayFocusImage.current = true;
    setViewer(null);
    setLoading(id);
    setFailedImage(null);
    setError("");
    setConfirmDelete(false);
    try {
      const image = await rawRequest<SnapshotImage>({
        op: "get_snapshot",
        meeting_id: meetingId,
        snapshot_id: id,
      });
      if (alive.current && sequence === epoch.current) {
        if (image.id !== id) throw new Error(translate("요청한 화면과 다른 이미지입니다."));
        setViewer(image);
      }
    } catch (cause) {
      if (alive.current && sequence === epoch.current) {
        setError(failure(cause));
        setFailedImage(id);
      }
    } finally {
      if (alive.current && sequence === epoch.current) setLoading(null);
    }
  }

  useLayoutEffect(() => {
    if (viewer && mayFocusImage.current) {
      mayFocusImage.current = false;
      viewerClose.current?.focus({ preventScroll: true });
      viewerRoot.current?.scrollIntoView?.({ block: "start" });
    }
  }, [viewer?.id]);

  const restoreOpener = (sequence: number) => {
    window.setTimeout(() => {
      if (!alive.current || epoch.current !== sequence) return;
      const target = imageOpener.current?.isConnected
        ? imageOpener.current
        : (galleryRoot.current?.querySelector<HTMLElement>("button:not(:disabled)") ??
          galleryRoot.current);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView?.({ block: "nearest" });
    }, 0);
  };

  const dismiss = () => {
    if (deletingRef.current) return;
    const sequence = ++epoch.current;
    mayFocusImage.current = false;
    setViewer(null);
    setLoading(null);
    setConfirmDelete(false);
    setFailedImage(null);
    setError("");
    restoreOpener(sequence);
  };

  useEffect(() => {
    if (reference && !deletingRef.current) {
      if (snapshots.some((item) => item.id === reference.id)) void open(reference.id);
      else setError(translate("이 화면 근거는 삭제되었거나 찾을 수 없습니다."));
    }
  }, [reference]);

  async function remove() {
    if (!viewer || active || busy || deletingRef.current) return;
    const id = viewer.id;
    const sequence = ++epoch.current;
    deletingRef.current = true;
    setDeleting(true);
    setError("");
    try {
      await rawRequest({ op: "delete_snapshot", meeting_id: meetingId, snapshot_id: id });
      if (alive.current && sequence === epoch.current) {
        const shouldRestore =
          viewerRoot.current?.contains(document.activeElement) ||
          document.activeElement === document.body;
        onDeleted(id);
        setViewer(null);
        setConfirmDelete(false);
        cached.current.delete(id);
        setCache(Object.fromEntries(cached.current));
        if (shouldRestore) restoreOpener(sequence);
      }
    } catch (cause) {
      if (alive.current && sequence === epoch.current) setError(failure(cause));
    } finally {
      deletingRef.current = false;
      if (alive.current) setDeleting(false);
    }
  }

  useEffect(() => {
    setPage((value) => Math.min(value, Math.max(0, Math.ceil(snapshots.length / 12) - 1)));
  }, [snapshots.length]);

  const visible = snapshots.slice(page * 12, page * 12 + 12);

  return (
    <section
      ref={galleryRoot}
      tabIndex={-1}
      className="snapshot-gallery"
      hidden={!snapshots.length && !error && !loading && !viewer}
      aria-label={t("회의 화면 기록")}
      onKeyDown={(event) => {
        if (
          event.key === "Escape" &&
          !event.nativeEvent.isComposing &&
          (viewer || loading || failedImage)
        ) {
          event.preventDefault();
          event.stopPropagation();
          dismiss();
        }
      }}
    >
      <div className="library-section-heading">
        <h3>
          <Monitor size={20} aria-hidden="true" />
          <span className="sr-only">{t("공유 화면")}</span>{" "}
          <span role="img" aria-label={t("{count}장", { count: total ?? snapshots.length })}>
            {total ?? snapshots.length}
          </span>
        </h3>
      </div>
      {!snapshots.length && <p className="library-help">{t("저장된 화면이 없습니다.")}</p>}
      <div className="snapshot-grid">
        {visible.map((item) => (
          <button
            key={item.id}
            disabled={deleting}
            onClick={(event) => {
              event.currentTarget.focus();
              void open(item.id);
            }}
            title={item.window_title}
            aria-label={t("화면 {id} {time} {app}", {
              id: item.id,
              time: elapsed(item.elapsed_ms),
              app: item.app_name,
            })}
          >
            <SnapshotThumbnail item={item} load={loadThumbnail} value={cache[item.id]} />
            <span className="snapshot-card-meta">
              <span className="sr-only">[{item.id}] </span>
              {elapsed(item.elapsed_ms)} · {item.app_name}
            </span>
            <span className="sr-only">{item.window_title}</span>
          </button>
        ))}
      </div>
      {snapshots.length > 12 && (
        <div className="snapshot-pagination">
          <button
            title={t("이전 화면")}
            aria-label={t("이전 화면")}
            disabled={deleting || page === 0}
            onClick={() => setPage(page - 1)}
          >
            <ChevronLeft size={20} aria-hidden="true" />
          </button>
          <span>
            {page + 1} / {Math.ceil(snapshots.length / 12)}
          </span>
          <button
            title={t("다음 화면")}
            aria-label={t("다음 화면")}
            disabled={deleting || (page + 1) * 12 >= snapshots.length}
            onClick={() => setPage(page + 1)}
          >
            <ChevronRight size={20} aria-hidden="true" />
          </button>
        </div>
      )}
      {error && (
        <div className="snapshot-error" role="alert">
          <p>{error}</p>
          <button
            onClick={(event) => {
              event.currentTarget.focus();
              setError("");
              if (failedImage) void open(failedImage, true);
              else visible.forEach((item) => loadThumbnail(item.id));
            }}
          >
            {t("화면 다시 불러오기")}
          </button>
        </div>
      )}
      {loading && (
        <div className="snapshot-loading" role="status">
          <LoaderCircle size={20} className="busy-icon" aria-hidden="true" />
          <span className="sr-only">{t("화면 [{id}] 불러오는 중…", { id: loading })}</span>
          <button title={t("불러오기 취소")} aria-label={t("불러오기 취소")} onClick={dismiss}>
            <X size={20} aria-hidden="true" />
          </button>
        </div>
      )}
      {viewer && (
        <div
          ref={viewerRoot}
          role="region"
          className="snapshot-viewer"
          aria-label={t("화면 {id} 상세", { id: viewer.id })}
        >
          <div className="snapshot-viewer-heading">
            <strong title={t("화면 {id}", { id: viewer.id })}>
              {elapsed(viewer.elapsed_ms)} · {viewer.app_name}
            </strong>
            <button
              ref={viewerClose}
              aria-label={t("캡처 화면 닫기")}
              disabled={deleting}
              title={t("캡처 화면 닫기")}
              onClick={dismiss}
            >
              <X size={20} aria-hidden="true" />
            </button>
          </div>
          <details className="snapshot-file-info">
            <summary title={t("캡처 정보")} aria-label={t("캡처 정보")}>
              <Info size={20} aria-hidden="true" />
            </summary>
            <p className="library-meta">
              {formatDate(viewer.captured_at, locale)} · {viewer.window_title}
            </p>
          </details>
          <ScreenImage
            key={viewer.id}
            src={`data:image/jpeg;base64,${viewer.jpeg_base64}`}
            alt={t("{app} 공유 화면 {id}", { app: viewer.app_name, id: viewer.id })}
            width={viewer.width}
            height={viewer.height}
            onError={() => {
              setError(t("화면 이미지를 표시하지 못했습니다. 다시 불러와 주세요."));
              setFailedImage(viewer.id);
              setViewer(null);
            }}
          />
          <details className="snapshot-ocr">
            <summary>{t("화면에서 읽은 글자")}</summary>
            <p className="snapshot-ocr-text">
              {viewer.ocr_text || t("읽을 수 있는 글자가 없습니다.")}
            </p>
          </details>
          <HelpDisclosure label={t("화면 글자 안내")}>
            <p>
              {t(
                "OCR 결과에는 오류가 있을 수 있습니다. 화면의 그림·도표 의미는 자동 해석하지 않습니다.",
              )}
            </p>
          </HelpDisclosure>
          {confirmDelete ? (
            <div className="library-confirm" role="alert">
              <p>
                {t(
                  "이 캡처 이미지와 OCR을 삭제할까요? 회의록에 남은 화면 번호는 더 이상 열 수 없습니다.",
                )}
              </p>
              <div>
                <button disabled={deleting} onClick={() => setConfirmDelete(false)}>
                  {t("삭제 취소")}
                </button>
                <button
                  className="library-danger"
                  disabled={deleting || active || busy}
                  onClick={() => void remove()}
                >
                  {t("이 화면 삭제")}
                </button>
              </div>
            </div>
          ) : (
            <button
              className="library-danger"
              disabled={active || busy}
              onClick={() => setConfirmDelete(true)}
            >
              {t("캡처 삭제")}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
