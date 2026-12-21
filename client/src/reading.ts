export interface Anchor {
  id: string;
  offset: number;
}
export function isNearBottom(el: HTMLElement) {
  return el.scrollHeight - el.clientHeight - el.scrollTop < 64;
}
export function captureAnchor(el: HTMLElement): Anchor | null {
  const top = el.getBoundingClientRect().top;
  for (const item of el.querySelectorAll<HTMLElement>("[data-paragraph]")) {
    const rect = item.getBoundingClientRect();
    if (rect.bottom > top) return { id: item.dataset.paragraph!, offset: rect.top - top };
  }
  return null;
}
export function restoreAnchor(el: HTMLElement, anchor: Anchor | null) {
  if (!anchor) return;
  for (const item of el.querySelectorAll<HTMLElement>("[data-paragraph]")) {
    if (item.dataset.paragraph !== anchor.id) continue;
    el.scrollTop += item.getBoundingClientRect().top - el.getBoundingClientRect().top - anchor.offset;
    break;
  }
}
