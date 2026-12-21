import { RefObject, useLayoutEffect, useRef, useState } from "react";
export const textScales = [100, 125, 150, 175, 200] as const;
const storageKey = "yeoul-text-scale";
export function useTextScale() {
  const [scale, setScale] = useState<number>(() => {
    try { const saved = Number(localStorage.getItem(storageKey)); return textScales.find(value => value === saved) ?? 100; }
    catch { return 100; }
  });
  useLayoutEffect(() => {
    document.documentElement.style.fontSize = `${16 * scale / 100}px`;
    try { localStorage.setItem(storageKey, String(scale)); } catch { /* Session-only enlargement still works. */ }
    const key = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey) return;
      if (!["+", "=", "-", "0"].includes(event.key)) return;
      event.preventDefault();
      setScale(value => event.key === "0" ? 100 : textScales[Math.max(0, Math.min(textScales.length - 1, textScales.findIndex(item => item === value) + (event.key === "-" ? -1 : 1)))]);
    };
    const storage=(event:StorageEvent)=>{if(event.key===storageKey){const value=Number(event.newValue);if(textScales.some(scale=>scale===value))setScale(value);}};
    window.addEventListener("storage",storage);
    document.addEventListener("keydown", key);
    return () => { window.removeEventListener("storage",storage);document.removeEventListener("keydown", key); document.documentElement.style.removeProperty("font-size"); };
  }, [scale]);
  return [scale, setScale] as const;
}

export const themeModes = ["dark", "light", "system"] as const;
export type ThemeMode = (typeof themeModes)[number];
const themeStorageKey = "yeoul-theme";
export function useTheme() {
  const [mode, setMode] = useState<ThemeMode>(() => {
    try {
      const saved = localStorage.getItem(themeStorageKey);
      return themeModes.find(value => value === saved) ?? "dark";
    } catch { return "dark"; }
  });
  useLayoutEffect(() => {
    try { localStorage.setItem(themeStorageKey, mode); } catch { /* Session-only theme still works. */ }
    const query = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: light)") : null;
    const apply = () => {
      const resolved = mode === "system" ? (query?.matches ? "light" : "dark") : mode;
      document.documentElement.dataset.theme = resolved;
    };
    apply();
    const storage = (event: StorageEvent) => {
      if (event.key === themeStorageKey && themeModes.includes(event.newValue as ThemeMode)) setMode(event.newValue as ThemeMode);
    };
    query?.addEventListener?.("change", apply);
    window.addEventListener("storage", storage);
    return () => {
      query?.removeEventListener?.("change", apply);
      window.removeEventListener("storage", storage);
    };
  }, [mode]);
  return [mode, setMode] as const;
}

// Match the browser's sequential focus order, including disclosures and links.
// Hidden controls inside closed details must never become a modal's first/last stop.
export function dialogTabStops(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(
    'button,input,select,textarea,summary,a[href],area[href],[tabindex],[contenteditable="true"],audio[controls],video[controls]'
  )).filter(element => {
    if (element.matches(':disabled,input[type="hidden"]') || element.getAttribute('tabindex') !== null && element.tabIndex < 0 || element.closest('[hidden],[inert],[aria-hidden="true"]')) return false;
    for (let parent: HTMLElement | null = element; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return false;
      if (parent instanceof HTMLDetailsElement && !parent.open && !Array.from(parent.children).find(child => child.tagName === 'SUMMARY')?.contains(element)) return false;
      if (parent === root) break;
    }
    return true;
  }).sort((a,b) => (a.tabIndex > 0 ? a.tabIndex : Infinity) - (b.tabIndex > 0 ? b.tabIndex : Infinity));
}

// Only the topmost modal handles keys/focus, including help opened from settings.
const modalStack: HTMLElement[] = [];
export function registerFocusModal(modal: HTMLElement) {
  modalStack.push(modal);
  return () => { const index = modalStack.lastIndexOf(modal); if (index >= 0) modalStack.splice(index, 1); };
}
export function ownsDialogFocus(modal: HTMLElement) {
  return modalStack.filter(element => element.isConnected).at(-1) === modal;
}

// Modal popovers must not leave keyboard focus behind their visible surface.
export function useDialogFocus(ref: RefObject<HTMLElement | null>, open: boolean, onClose: () => void) {
  const close = useRef(onClose); close.current = onClose;
  useLayoutEffect(() => {
    const modal = ref.current;
    if (!open || !modal) return;
    const previous = document.activeElement as HTMLElement | null;
    const unregister = registerFocusModal(modal);
    // Native dialogs enter the browser's modal layer, including WKWebView's AX tree.
    if (modal instanceof HTMLDialogElement && !modal.open) {
      if (typeof modal.showModal === "function") modal.showModal();
      else modal.setAttribute("open", "");
    }
    const controls = () => dialogTabStops(modal);
    const siblings: { element: HTMLElement; inert: boolean; ariaHidden: string | null }[] = [];
    for (let branch: HTMLElement = modal; branch.parentElement; branch = branch.parentElement) {
      for (const other of Array.from(branch.parentElement.children)) {
        if (other !== branch && other instanceof HTMLElement) { siblings.push({ element: other, inert: Boolean(other.inert), ariaHidden: other.getAttribute("aria-hidden") }); other.inert = true; other.setAttribute("aria-hidden", "true"); }
      }
      if (branch.parentElement === document.body) break;
    }
    (controls()[0] ?? modal).focus();
    const key = (event: KeyboardEvent) => {
      if (!ownsDialogFocus(modal)) return;
      if (event.key === "Escape") { if (event.isComposing) return; event.preventDefault(); event.stopPropagation(); close.current(); }
      if (event.key !== "Tab") return;
      const items = controls(), first = items[0], last = items[items.length - 1];
      if (!first) { event.preventDefault(); modal.focus(); }
      else if (event.shiftKey && (document.activeElement === first || !modal.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !modal.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    };
    const focus = (event: FocusEvent) => { if (ownsDialogFocus(modal) && !modal.contains(event.target as Node)) (controls()[0] ?? modal).focus(); };
    document.addEventListener("keydown", key, true); document.addEventListener("focusin", focus, true);
    return () => {
      document.removeEventListener("keydown", key, true); document.removeEventListener("focusin", focus, true);
      unregister();
      if (modal instanceof HTMLDialogElement && modal.open && typeof modal.close === "function") modal.close();
      for (const { element, inert, ariaHidden } of siblings) { element.inert = inert; if(ariaHidden===null)element.removeAttribute("aria-hidden");else element.setAttribute("aria-hidden",ariaHidden); }
      if (previous?.isConnected) previous.focus({ preventScroll: true });
    };
  }, [ref, open]);
}
