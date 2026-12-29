import type { Term } from "./MeetingContext";

export const GLOSSARY_LANGUAGES = ["ko", "en", "ru", "vi", "km", "bn"] as const;
export const MAX_GLOSSARY_TERMS = 100;

export const normalizeGlossaryKey = (value: string) =>
  value.normalize("NFKC").trim().toLocaleLowerCase();

function parseCsvLine(line: string, delimiter: string): string[] {
  const cells: string[] = [];
  let current = "";
  let inQuotes = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (inQuotes) {
      if (ch === '"') {
        if (line[i + 1] === '"') {
          current += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        current += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === delimiter) {
      cells.push(current.trim());
      current = "";
    } else {
      current += ch;
    }
  }
  cells.push(current.trim());
  return cells;
}

function normalizeEntry(raw: unknown): Term | null {
  if (typeof raw === "string") {
    const term = raw.trim().slice(0, 80);
    return term ? { term, translations: {}, enabled: true } : null;
  }
  if (!raw || typeof raw !== "object") return null;
  const record = raw as Record<string, unknown>;
  const term = String(record.term ?? record.name ?? "").trim().slice(0, 80);
  if (!term) return null;
  const translations: Record<string, string> = {};
  const nested = record.translations;
  if (nested && typeof nested === "object") {
    for (const lang of GLOSSARY_LANGUAGES) {
      const value = (nested as Record<string, unknown>)[lang];
      if (typeof value === "string" && value.trim()) {
        translations[lang] = value.trim().slice(0, 120);
      }
    }
  }
  for (const lang of GLOSSARY_LANGUAGES) {
    const direct = record[lang];
    if (typeof direct === "string" && direct.trim() && !translations[lang]) {
      translations[lang] = direct.trim().slice(0, 120);
    }
  }
  const enabled =
    typeof record.enabled === "boolean"
      ? record.enabled
      : typeof record.enabled === "string"
        ? !["false", "0", "no", "off"].includes(record.enabled.trim().toLowerCase())
        : true;
  return { term, translations, enabled };
}

function isHeaderRow(cells: string[]): boolean {
  const first = (cells[0] ?? "").trim().toLowerCase();
  const second = (cells[1] ?? "").trim().toLowerCase();
  return (
    ["term", "기본 표기", "용어", "기본표기"].includes(first) &&
    (cells.length === 1 ||
      ["ko", "en", "korean", "english", "한국어", "영어", "한국어 표기", "영어 표기"].includes(second))
  );
}

export function parseBulkGlossary(raw: string): Term[] {
  const trimmed = raw.replace(/^\uFEFF/, "").trim();
  if (!trimmed) return [];

  if (trimmed.startsWith("[") || trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed);
      const list = Array.isArray(parsed)
        ? parsed
        : parsed && typeof parsed === "object" && Array.isArray((parsed as { entries?: unknown[] }).entries)
          ? (parsed as { entries: unknown[] }).entries
          : null;
      if (list) {
        return list.map(normalizeEntry).filter((item): item is Term => item !== null);
      }
    } catch {
      // Fall through to line/CSV parsing if input merely started with a brace/bracket.
    }
  }

  const lines = trimmed.split(/\r?\n/);
  const items: Term[] = [];
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i].trim();
    if (!line || line.startsWith("#")) continue;
    let cells: string[];
    if (line.includes("\t")) {
      cells = parseCsvLine(line, "\t");
    } else if (line.includes(",")) {
      cells = parseCsvLine(line, ",");
    } else if (line.includes("->")) {
      cells = line.split("->").map((part) => part.trim());
    } else if (line.includes("=")) {
      cells = line.split("=").map((part) => part.trim());
    } else {
      cells = [line];
    }
    if (i === 0 && isHeaderRow(cells)) continue;
    const term = (cells[0] ?? "").trim().slice(0, 80);
    if (!term) continue;
    const translations: Record<string, string> = {};
    GLOSSARY_LANGUAGES.forEach((lang, idx) => {
      const value = (cells[idx + 1] ?? "").trim().slice(0, 120);
      if (value) translations[lang] = value;
    });
    const rawEnabled = (cells[GLOSSARY_LANGUAGES.length + 1] ?? "").trim().toLowerCase();
    const enabled = rawEnabled ? !["false", "0", "no", "off"].includes(rawEnabled) : true;
    items.push({ term, translations, enabled });
  }
  return items;
}

export interface BulkMergeResult {
  entries: Term[];
  added: number;
  skippedDuplicate: number;
  skippedLimit: number;
}

export function mergeGlossaryEntries(
  existing: Term[],
  incoming: Term[],
  maxTerms = MAX_GLOSSARY_TERMS,
): BulkMergeResult {
  const seen = new Set(existing.map((entry) => normalizeGlossaryKey(entry.term)));
  const next = [...existing];
  let added = 0;
  let skippedDuplicate = 0;
  let skippedLimit = 0;

  for (const item of incoming) {
    const key = normalizeGlossaryKey(item.term);
    if (!key) continue;
    if (seen.has(key)) {
      skippedDuplicate += 1;
      continue;
    }
    if (next.length >= maxTerms) {
      skippedLimit += 1;
      continue;
    }
    seen.add(key);
    next.push(item);
    added += 1;
  }

  return { entries: next, added, skippedDuplicate, skippedLimit };
}

function escapeCsvCell(value: string): string {
  if (/[",\r\n]/.test(value)) {
    return `"${value.replace(/"/g, '""')}"`;
  }
  return value;
}

export function serializeGlossaryJson(entries: Term[], revision: number): string {
  return JSON.stringify({ revision, entries }, null, 2);
}

export function serializeGlossaryCsv(entries: Term[]): string {
  const header = ["term", ...GLOSSARY_LANGUAGES, "enabled"].join(",");
  const rows = entries.map((entry) =>
    [
      entry.term,
      ...GLOSSARY_LANGUAGES.map((lang) => entry.translations[lang] ?? ""),
      entry.enabled ? "true" : "false",
    ]
      .map(escapeCsvCell)
      .join(","),
  );
  return `\uFEFF${[header, ...rows].join("\n")}\n`;
}
