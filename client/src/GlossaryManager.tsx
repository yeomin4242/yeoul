import React, { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Check,
  ChevronDown,
  Copy,
  Download,
  FileUp,
  LoaderCircle,
  Pencil,
  Plus,
  RotateCcw,
  Save,
  Search,
  Trash2,
  Undo2,
  Upload,
} from "lucide-react";
import { invoke } from "./api";
import { useT } from "./i18n";
import type { Glossary, Term } from "./MeetingContext";
import {
  MAX_GLOSSARY_TERMS,
  mergeGlossaryEntries,
  normalizeGlossaryKey,
  parseBulkGlossary,
  serializeGlossaryCsv,
  serializeGlossaryJson,
} from "./glossaryTransfer";
import { ActionFeedback } from "./ui/ActionFeedback";
import { HelpDisclosure } from "./ui/HelpDisclosure";

const languageNames: Record<string, string> = {
  ko: "한국어",
  en: "English",
  ru: "Русский",
  vi: "Tiếng Việt",
  km: "ខ្មែរ",
  bn: "বাংলা",
};
const vocabularyDraftKey = "yeoul-vocabulary-draft";
const MAX_TERMS = MAX_GLOSSARY_TERMS;

const readDraft = () => {
  try {
    return JSON.parse(localStorage.getItem(vocabularyDraftKey) ?? "null");
  } catch {
    return null;
  }
};

const normalizeKey = normalizeGlossaryKey;

function downloadTextFile(filename: string, content: string, mime: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function GlossaryManager({
  disabled,
  onBusy,
}: {
  disabled: boolean;
  onBusy?: (busy: boolean) => void;
}) {
  const { t } = useT();
  const [catalog, setCatalog] = useState<Glossary | null>(null);
  const [draft, setDraft] = useState<Term[]>([]);
  const [base, setBase] = useState(0);
  const [editing, setEditing] = useState<number | null>(null);
  const [filter, setFilter] = useState("");
  const [newTerm, setNewTerm] = useState("");
  const [newKo, setNewKo] = useState("");
  const [newEn, setNewEn] = useState("");
  const [showBulk, setShowBulk] = useState(false);
  const [bulkText, setBulkText] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const alive = useRef(true);
  const epoch = useRef(0);
  const termInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const dirty = !!catalog && JSON.stringify(draft) !== JSON.stringify(catalog.entries);
  const enabledCount = draft.filter((entry) => entry.enabled).length;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      epoch.current++;
      onBusy?.(false);
    };
  }, []);

  useEffect(() => {
    onBusy?.(saving);
  }, [saving, onBusy]);

  useEffect(() => {
    if (!catalog) return;
    try {
      if (dirty) {
        localStorage.setItem(vocabularyDraftKey, JSON.stringify({ revision: base, entries: draft }));
      } else {
        localStorage.removeItem(vocabularyDraftKey);
      }
    } catch {
      setError("용어 초안을 이 Mac에 보관하지 못했습니다.");
    }
  }, [draft, base, catalog, dirty]);

  const load = async (recover = true) => {
    const sequence = ++epoch.current;
    setBusy(true);
    setError("");
    try {
      const result = await invoke<Glossary>("library_request", { request: { op: "glossary" } });
      if (!alive.current || sequence !== epoch.current) return;
      if (!result || !Number.isInteger(result.revision) || !Array.isArray(result.entries)) {
        throw new Error(t("용어 사전 응답을 확인할 수 없습니다."));
      }
      setCatalog(result);
      const saved = recover ? readDraft() : null;
      if (
        saved &&
        Number.isInteger(saved.revision) &&
        Array.isArray(saved.entries) &&
        JSON.stringify(saved.entries) !== JSON.stringify(result.entries)
      ) {
        setDraft(saved.entries);
        setBase(saved.revision);
        setNotice(
          saved.revision === result.revision
            ? "저장하지 않은 용어 초안을 복구했습니다."
            : "용어 초안을 복구했습니다. 서버 사전도 바뀌었으므로 초안을 복사하고 최신 사전을 확인해 주세요."
        );
      } else {
        setDraft(result.entries);
        setBase(result.revision);
        if (!recover) setNotice("최신 용어 사전을 불러왔습니다.");
      }
      setEditing(null);
    } catch (cause) {
      if (alive.current && sequence === epoch.current) setError(String(cause));
    } finally {
      if (alive.current && sequence === epoch.current) {
        setBusy(false);
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    void load(true);
    const onUpdated = (event: Event) => {
      const next = (event as CustomEvent<Glossary>).detail;
      if (!alive.current || !next || !Number.isInteger(next.revision) || !Array.isArray(next.entries)) return;
      setCatalog(next);
      setDraft(next.entries);
      setBase(next.revision);
      setEditing(null);
    };
    window.addEventListener("yeoul-glossary-updated", onUpdated);
    return () => window.removeEventListener("yeoul-glossary-updated", onUpdated);
  }, []);

  const saveGlossary = async () => {
    if (busy || saving || disabled || !catalog) return;
    const sequence = ++epoch.current;
    setBusy(true);
    setSaving(true);
    setError("");
    try {
      const cleaned = draft.map((entry) => ({
        term: entry.term.trim(),
        translations: Object.fromEntries(
          Object.entries(entry.translations)
            .map(([lang, val]) => [lang, val.trim()])
            .filter(([, val]) => Boolean(val))
        ),
        enabled: entry.enabled,
      }));
      const result = await invoke<Glossary>("library_request", {
        request: { op: "save_glossary", expected_revision: base, entries: cleaned },
      });
      if (alive.current && sequence === epoch.current) {
        setCatalog(result);
        setDraft(result.entries);
        setBase(result.revision);
        setEditing(null);
        setNotice("용어 사전을 저장했습니다.");
        window.dispatchEvent(new CustomEvent("yeoul-glossary-updated", { detail: result }));
      }
    } catch (cause) {
      if (alive.current && sequence === epoch.current) setError(String(cause));
    } finally {
      if (alive.current && sequence === epoch.current) {
        setBusy(false);
        setSaving(false);
      }
    }
  };

  const addTerm = (event: React.FormEvent) => {
    event.preventDefault();
    if (disabled || busy || !catalog) return;
    const term = newTerm.trim();
    if (!term) return;
    if (draft.length >= MAX_TERMS) {
      setError(t("용어는 최대 100개까지 등록할 수 있습니다."));
      return;
    }
    const key = normalizeKey(term);
    if (draft.some((entry) => normalizeKey(entry.term) === key)) {
      setError(t("이미 등록된 용어입니다."));
      return;
    }
    const translations: Record<string, string> = {};
    if (newKo.trim()) translations.ko = newKo.trim();
    if (newEn.trim()) translations.en = newEn.trim();
    setError("");
    setDraft((items) => [...items, { term, translations, enabled: true }]);
    setNewTerm("");
    setNewKo("");
    setNewEn("");
    setNotice("");
    termInput.current?.focus();
  };

  const updateTerm = (index: number, patch: Partial<Term>) =>
    setDraft((items) => items.map((entry, i) => (i === index ? { ...entry, ...patch } : entry)));

  const removeTerm = (index: number) => {
    setDraft((items) => items.filter((_, i) => i !== index));
    if (editing === index) setEditing(null);
    else if (editing !== null && editing > index) setEditing(editing - 1);
  };

  const applyBulkImport = (raw: string) => {
    if (disabled || busy || !catalog) return;
    const parsed = parseBulkGlossary(raw);
    if (parsed.length === 0) {
      setError(t("가져올 수 있는 용어가 없습니다. 한 줄에 하나씩 입력하거나 CSV·JSON 형식을 확인해 주세요."));
      return;
    }
    const result = mergeGlossaryEntries(draft, parsed, MAX_TERMS);
    setError("");
    if (result.added > 0) {
      setDraft(result.entries);
      setBulkText("");
    }
    const parts: string[] = [t("{count}개 용어를 추가했습니다.", { count: result.added })];
    if (result.skippedDuplicate > 0) {
      parts.push(t("중복 {count}개 제외", { count: result.skippedDuplicate }));
    }
    if (result.skippedLimit > 0) {
      parts.push(t("최대 100개 초과 {count}개 제외", { count: result.skippedLimit }));
    }
    setNotice(parts.join(" · "));
  };

  const handleFileImport = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const text = await file.text();
      if (alive.current) applyBulkImport(text);
    } catch (cause) {
      if (alive.current) setError(String(cause));
    }
  };

  const exportJson = () => {
    downloadTextFile(
      "yeoul-glossary.json",
      serializeGlossaryJson(draft, base),
      "application/json;charset=utf-8",
    );
    setNotice(t("JSON 파일로 내보냈습니다."));
  };

  const exportCsv = () => {
    downloadTextFile(
      "yeoul-glossary.csv",
      serializeGlossaryCsv(draft),
      "text/csv;charset=utf-8",
    );
    setNotice(t("CSV 파일로 내보냈습니다."));
  };

  const needle = normalizeKey(filter);
  const visible = draft
    .map((entry, index) => ({ entry, index }))
    .filter(
      ({ entry }) =>
        !needle ||
        normalizeKey(entry.term).includes(needle) ||
        Object.values(entry.translations).some((v) => normalizeKey(v).includes(needle))
    );

  return (
    <section className="preparations-workspace glossary-pane" aria-label={t("용어 사전 관리")}>
      <div className="glossary-header">
        <div className="glossary-title-group">
          <h2>{t("용어 사전")}</h2>
          <p className="glossary-meta">
            {t("총 {total} / 100개 · 사용 중 {active}개", { total: draft.length, active: enabledCount })}
          </p>
        </div>
        <div className="glossary-actions" role="group" aria-label={t("용어 사전 저장 도구")}>
          <button
            type="button"
            className={dirty ? "library-primary" : undefined}
            disabled={!dirty || disabled || busy}
            onClick={() => void saveGlossary()}
          >
            <Save size={16} aria-hidden="true" />
            <span>{t("용어 사전 저장")}</span>
          </button>
          {dirty && catalog && (
            <button
              type="button"
              disabled={disabled || busy}
              onClick={() => {
                setDraft(catalog.entries);
                setBase(catalog.revision);
                setEditing(null);
                setError("");
                setNotice("저장하지 않은 변경을 되돌렸습니다.");
              }}
            >
              <Undo2 size={16} aria-hidden="true" />
              <span>{t("변경 되돌리기")}</span>
            </button>
          )}
          <button
            type="button"
            title={t("일괄 가져오기 · 내보내기")}
            aria-label={t("일괄 가져오기 · 내보내기")}
            aria-expanded={showBulk}
            disabled={disabled || busy || !catalog}
            onClick={() => setShowBulk((open) => !open)}
          >
            <Upload size={16} aria-hidden="true" />
            <span>{t("가져오기·내보내기")}</span>
          </button>
          <button
            type="button"
            title={t("최신 서버 사전 사용")}
            aria-label={t("최신 서버 사전 사용")}
            disabled={disabled || busy}
            onClick={() => void load(false)}
          >
            <RotateCcw size={16} aria-hidden="true" />
            <span>{t("새로고침")}</span>
          </button>
          {dirty && (
            <button
              type="button"
              title={t("용어 초안 복사")}
              aria-label={t("용어 초안 복사")}
              onClick={() =>
                void invoke("copy_notes", { text: JSON.stringify({ revision: base, entries: draft }, null, 2) })
                  .then(() => setNotice("용어 초안을 복사했습니다."))
                  .catch((cause) => setError(String(cause)))
              }
            >
              {notice === "용어 초안을 복사했습니다." ? (
                <Check size={16} aria-hidden="true" />
              ) : (
                <Copy size={16} aria-hidden="true" />
              )}
              <span>{t("초안 복사")}</span>
            </button>
          )}
          <HelpDisclosure label={t("용어 사전 안내")}>
            <p>
              {t(
                "최대 100개까지 등록할 수 있습니다. 저장한 용어는 실시간 인식·번역과 회의 종료 후 고정밀 재전사(문맥 교정)에 함께 반영됩니다."
              )}
            </p>
          </HelpDisclosure>
        </div>
      </div>

      <form className="glossary-quick-add" onSubmit={addTerm} aria-label={t("새 용어 빠르게 추가")}>
        <div className="glossary-quick-primary">
          <label>
            <span>{t("기본 표기")}</span>
            <input
              ref={termInput}
              aria-label={t("새 용어 기본 표기")}
              placeholder={t("예: GraphQL, WebRTC, 쿠버네티스")}
              maxLength={80}
              value={newTerm}
              disabled={disabled || busy || !catalog || draft.length >= MAX_TERMS}
              onChange={(event) => {
                setNewTerm(event.target.value);
                if (error) setError("");
              }}
            />
          </label>
          <button
            type="submit"
            className="glossary-add-button"
            disabled={disabled || busy || !catalog || !newTerm.trim() || draft.length >= MAX_TERMS}
          >
            <Plus size={16} aria-hidden="true" />
            <span>{t("용어 추가")}</span>
          </button>
        </div>
        <div className="glossary-quick-translations">
          <label>
            <span>{t("한국어 표기 (선택)")}</span>
            <input
              aria-label={t("새 용어 한국어 표기")}
              placeholder={t("예: 쿠버네티스")}
              maxLength={120}
              value={newKo}
              disabled={disabled || busy || !catalog || draft.length >= MAX_TERMS}
              onChange={(event) => setNewKo(event.target.value)}
            />
          </label>
          <label>
            <span>{t("영어 표기 (선택)")}</span>
            <input
              aria-label={t("새 용어 영어 표기")}
              placeholder={t("예: Kubernetes")}
              maxLength={120}
              value={newEn}
              disabled={disabled || busy || !catalog || draft.length >= MAX_TERMS}
              onChange={(event) => setNewEn(event.target.value)}
            />
          </label>
        </div>
      </form>

      {showBulk && (
        <section className="glossary-bulk-panel" aria-label={t("용어 일괄 가져오기 및 내보내기")}>
          <div className="glossary-bulk-head">
            <div>
              <h3>{t("일괄 가져오기 · 내보내기")}</h3>
              <p className="glossary-meta">
                {t("CSV, JSON 파일을 불러오거나 여러 줄을 붙여넣어 한 번에 등록할 수 있습니다.")}
              </p>
            </div>
            <div className="glossary-bulk-buttons">
              <input
                ref={fileInput}
                type="file"
                accept=".json,.csv,.tsv,.txt"
                className="sr-only"
                aria-label={t("용어 사전 파일 선택")}
                onChange={(event) => void handleFileImport(event)}
              />
              <button
                type="button"
                disabled={disabled || busy || !catalog || draft.length >= MAX_TERMS}
                onClick={() => fileInput.current?.click()}
              >
                <FileUp size={15} aria-hidden="true" />
                <span>{t("파일 불러오기")}</span>
              </button>
              <button
                type="button"
                disabled={draft.length === 0}
                onClick={exportJson}
              >
                <Download size={15} aria-hidden="true" />
                <span>{t("JSON 내보내기")}</span>
              </button>
              <button
                type="button"
                disabled={draft.length === 0}
                onClick={exportCsv}
              >
                <Download size={15} aria-hidden="true" />
                <span>{t("CSV 내보내기")}</span>
              </button>
            </div>
          </div>
          <label className="glossary-bulk-input">
            <span className="sr-only">{t("여러 줄 용어 또는 CSV·JSON 붙여넣기")}</span>
            <textarea
              rows={4}
              aria-label={t("여러 줄 용어 또는 CSV·JSON 붙여넣기")}
              placeholder={t("한 줄에 하나씩 입력하거나 CSV·JSON을 붙여넣으세요\n예: Kubernetes, 쿠버네티스, Kubernetes")}
              value={bulkText}
              disabled={disabled || busy || !catalog || draft.length >= MAX_TERMS}
              onChange={(event) => {
                setBulkText(event.target.value);
                if (error) setError("");
              }}
            />
          </label>
          <div className="glossary-bulk-footer">
            <button
              type="button"
              className="library-primary"
              disabled={disabled || busy || !catalog || !bulkText.trim() || draft.length >= MAX_TERMS}
              onClick={() => applyBulkImport(bulkText)}
            >
              <Plus size={15} aria-hidden="true" />
              <span>{t("목록에 일괄 추가")}</span>
            </button>
            <button type="button" onClick={() => setShowBulk(false)}>
              {t("닫기")}
            </button>
          </div>
        </section>
      )}

      {dirty && (
        <p role="status" className="context-dirty-banner">
          <Pencil size={15} aria-hidden="true" />
          <span>{t("저장하지 않은 변경이 있습니다. ‘용어 사전 저장’을 눌러 반영해 주세요.")}</span>
        </p>
      )}
      <ActionFeedback
        message={notice ? t(notice) : ""}
        completed={[
          t("용어 사전을 저장했습니다."),
          t("용어 초안을 복사했습니다."),
          t("최신 용어 사전을 불러왔습니다."),
          t("저장하지 않은 변경을 되돌렸습니다."),
        ]}
      />
      {error && <p role="alert">{error}</p>}

      {loading ? (
        <p role="status" className="library-loading-row">
          <LoaderCircle size={18} className="busy-icon" aria-hidden="true" />
          <span>{t("용어 사전을 불러오는 중…")}</span>
        </p>
      ) : draft.length === 0 ? (
        <div className="glossary-empty">
          <BookOpen size={24} aria-hidden="true" />
          <p>{t("등록된 용어가 없습니다.")}</p>
          <p className="glossary-meta">
            {t("프로젝트 이름, 기술 용어, 약어(예: GraphQL, WebRTC, Kubernetes)를 등록하면 번역과 고정밀 재전사 정확도가 올라갑니다.")}
          </p>
        </div>
      ) : (
        <>
          <label className="glossary-search">
            <Search size={18} aria-hidden="true" />
            <input
              type="search"
              aria-label={t("등록된 용어 검색")}
              placeholder={t("용어 또는 언어별 표기 검색")}
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
          </label>
          {visible.length === 0 ? (
            <p className="glossary-meta">{t("검색어와 일치하는 용어가 없습니다.")}</p>
          ) : (
            <ul className="glossary-list">
              {visible.map(({ entry, index }) => {
                const termLabel = entry.term || t("용어 {index}", { index: index + 1 });
                const isExpanded = editing === index;
                const pairs = Object.entries(entry.translations).filter(([, value]) => value.trim());
                return (
                  <li key={index} className={`glossary-item${entry.enabled ? "" : " is-disabled"}`}>
                    <div className="glossary-item-row">
                      <label className="glossary-toggle">
                        <input
                          type="checkbox"
                          aria-label={t("{term} 사용", { term: termLabel })}
                          checked={entry.enabled}
                          disabled={disabled || busy}
                          onChange={(event) => updateTerm(index, { enabled: event.target.checked })}
                        />
                      </label>
                      <div className="glossary-item-body">
                        <strong>{entry.term || t("새 용어 {index}", { index: index + 1 })}</strong>
                        {pairs.length > 0 && (
                          <div className="glossary-badges">
                            {pairs.map(([lang, val]) => (
                              <span key={lang} className="glossary-badge">
                                {languageNames[lang] ?? lang}: {val}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                      <div className="glossary-item-controls">
                        <button
                          type="button"
                          title={isExpanded ? t("{term} 접기", { term: termLabel }) : t("{term} 편집", { term: termLabel })}
                          aria-label={isExpanded ? t("접기 {term}", { term: termLabel }) : t("편집 {term}", { term: termLabel })}
                          aria-expanded={isExpanded}
                          disabled={disabled || busy}
                          onClick={() => setEditing(isExpanded ? null : index)}
                        >
                          {isExpanded ? <ChevronDown size={18} aria-hidden="true" /> : <Pencil size={18} aria-hidden="true" />}
                        </button>
                        <button
                          type="button"
                          title={t("{term} 제거", { term: termLabel })}
                          aria-label={t("{term} 제거", { term: termLabel })}
                          disabled={disabled || busy}
                          onClick={() => removeTerm(index)}
                        >
                          <Trash2 size={18} aria-hidden="true" />
                        </button>
                      </div>
                    </div>
                    {isExpanded && (
                      <fieldset className="glossary-item-editor">
                        <legend>{t("용어 {index} 편집", { index: index + 1 })}</legend>
                        <label>
                          <span>{t("기본 표기")}</span>
                          <input
                            aria-label={t("용어 기본 표기")}
                            value={entry.term}
                            maxLength={80}
                            disabled={disabled || busy}
                            onChange={(event) => updateTerm(index, { term: event.target.value })}
                          />
                        </label>
                        <div className="glossary-lang-grid">
                          {Object.entries(languageNames).map(([lang, label]) => (
                            <label key={lang}>
                              <span>{t("{language} 표기", { language: label })}</span>
                              <input
                                aria-label={t("{language} 선호 표기", { language: label })}
                                value={entry.translations[lang] ?? ""}
                                maxLength={120}
                                disabled={disabled || busy}
                                onChange={(event) =>
                                  updateTerm(index, {
                                    translations: { ...entry.translations, [lang]: event.target.value },
                                  })
                                }
                              />
                            </label>
                          ))}
                        </div>
                      </fieldset>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
