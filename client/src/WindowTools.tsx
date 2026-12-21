import React, {useEffect, useRef} from "react";
import {Check, Minus, MoreHorizontal, PanelRight, Pin} from "lucide-react";
import {useT} from "./i18n";

/** Less frequent window actions share a native disclosure, with ordinary Tab navigation. */
export function WindowTools({pinned, onPin, onPlacement, onMinimize}: {
  pinned: boolean; onPin: () => void; onPlacement: () => void; onMinimize: () => void;
}) {
  const {t} = useT();
  const root = useRef<HTMLDetailsElement>(null);
  const close = (restoreFocus = false) => {
    if (!root.current?.open) return;
    root.current.open = false;
    if (restoreFocus) root.current.querySelector("summary")?.focus();
  };
  useEffect(() => {
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) close(); };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, []);
  const run = (action: () => void) => { close(true); action(); };
  return <details ref={root} className="window-tools" onBlur={event => {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget as Node)) close();
  }} onKeyDown={event => {
    if (event.key === "Escape" && root.current?.open) { event.preventDefault(); event.stopPropagation(); close(true); }
  }}>
    <summary title={t("창 도구")} aria-label={t("창 도구")}><MoreHorizontal size={20} aria-hidden="true"/><span className="sr-only">{t("창 도구")}</span></summary>
    <div className="window-tools-panel" role="group" aria-label={t("창 조작")}>
      <button className="window-tool-action" onClick={() => run(onPlacement)}><PanelRight size={20} aria-hidden="true"/><span className="window-tool-label">{t("창 위치")}</span><span className="window-tool-state" aria-hidden="true"/></button>
      <button className="window-tool-action" aria-pressed={pinned} onClick={() => run(onPin)}><Pin size={20} aria-hidden="true"/><span className="window-tool-label">{t("항상 위에")}</span><span className="window-tool-state" aria-hidden="true">{pinned && <Check size={20}/>}</span></button>
      <button className="window-tool-action window-tool-minimize" onClick={() => run(onMinimize)}><Minus size={20} aria-hidden="true"/><span className="window-tool-label">{t("최소화")}</span><span className="window-tool-state" aria-hidden="true"/></button>
    </div>
  </details>;
}
