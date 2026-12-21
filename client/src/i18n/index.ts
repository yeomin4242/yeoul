import { useEffect, useState } from "react";

export const uiLocales = ["ko", "en"] as const;
export type UiLocale = (typeof uiLocales)[number];

export const UI_LOCALE_STORAGE_KEY = "yeoul-ui-locale";

let loadedEnMessages: Record<string, string> | null = null;
let loadingEnPromise: Promise<Record<string, string>> | null = null;
let catalogVersion = 0;

type Listener = (locale: UiLocale, version: number) => void;
const listeners = new Set<Listener>();

function notify(locale: UiLocale): void {
  for (const listener of listeners) {
    listener(locale, catalogVersion);
  }
}

function normalizeLocale(value: string | null | undefined): UiLocale {
  return value === "en" ? "en" : "ko";
}

function readStoredLocale(): UiLocale {
  try {
    return normalizeLocale(localStorage.getItem(UI_LOCALE_STORAGE_KEY));
  } catch {
    return "ko";
  }
}

let currentLocale: UiLocale = readStoredLocale();

export async function ensureLocaleLoaded(
  locale: UiLocale = getLocale(),
): Promise<void> {
  if (locale !== "en" || loadedEnMessages) return;
  if (!loadingEnPromise) {
    loadingEnPromise = import("./en").then((mod) => {
      loadedEnMessages = mod.enMessages;
      catalogVersion += 1;
      notify(currentLocale);
      return loadedEnMessages;
    });
  }
  await loadingEnPromise;
}

export function getLocale(): UiLocale {
  const stored = readStoredLocale();
  if (stored !== currentLocale) {
    currentLocale = stored;
  }
  return currentLocale;
}

export function setLocale(next: UiLocale): void {
  const normalized = normalizeLocale(next);
  currentLocale = normalized;
  try {
    localStorage.setItem(UI_LOCALE_STORAGE_KEY, normalized);
  } catch {
    // Session-only locale switching still works if storage is unavailable.
  }
  if (typeof document !== "undefined") {
    document.documentElement.lang = normalized;
  }
  if (normalized === "en" && !loadedEnMessages) {
    void ensureLocaleLoaded("en");
  }
  notify(normalized);
}

export function useLocale(): readonly [UiLocale, (next: UiLocale) => void] {
  const [state, setState] = useState<{ locale: UiLocale; version: number }>(
    () => ({ locale: getLocale(), version: catalogVersion }),
  );

  useEffect(() => {
    const sync: Listener = (next, version) => {
      setState({ locale: next, version });
    };
    listeners.add(sync);
    const current = getLocale();
    if (typeof document !== "undefined") {
      document.documentElement.lang = current;
    }
    if (current === "en" && !loadedEnMessages) {
      void ensureLocaleLoaded("en");
    }
    setState((prev) =>
      prev.locale === current && prev.version === catalogVersion
        ? prev
        : { locale: current, version: catalogVersion },
    );

    const onStorage = (event: StorageEvent) => {
      if (event.key === UI_LOCALE_STORAGE_KEY || event.key === null) {
        const updated = readStoredLocale();
        currentLocale = updated;
        if (typeof document !== "undefined") {
          document.documentElement.lang = updated;
        }
        if (updated === "en" && !loadedEnMessages) {
          void ensureLocaleLoaded("en");
        }
        setState({ locale: updated, version: catalogVersion });
      }
    };
    window.addEventListener("storage", onStorage);
    return () => {
      listeners.delete(sync);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  return [state.locale, setLocale] as const;
}

export function formatMessage(
  template: string,
  params?: Record<string, string | number>,
): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (match, key: string) =>
    key in params ? String(params[key]) : match,
  );
}

export function t(
  ko: string,
  params?: Record<string, string | number>,
  localeOverride?: UiLocale,
): string {
  const locale = localeOverride ?? getLocale();
  const template = locale === "en" ? (loadedEnMessages?.[ko] ?? ko) : ko;
  return formatMessage(template, params);
}

export function useT() {
  const [locale, updateLocale] = useLocale();
  const translate = (ko: string, params?: Record<string, string | number>) =>
    t(ko, params, locale);
  return { t: translate, locale, setLocale: updateLocale };
}

export function dateLocale(localeOverride?: UiLocale): string {
  return (localeOverride ?? getLocale()) === "en" ? "en-US" : "ko-KR";
}
