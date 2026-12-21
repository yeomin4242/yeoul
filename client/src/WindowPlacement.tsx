import { ownsDialogFocus, registerFocusModal } from "./accessibility";
import { useT } from "./i18n";
import {HelpDisclosure} from "./ui/HelpDisclosure";
import React, { useEffect, useRef, useState } from "react";
import { Check, X } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
export type WindowAnchor = "right" | "left" | "top" | "bottom";
export interface Placement { anchor: WindowAnchor; configured: boolean }
const choices: { value: WindowAnchor; label: string }[] = [
  { value: "right", label: "오른쪽" }, { value: "left", label: "왼쪽" },
  { value: "top", label: "위쪽" }, { value: "bottom", label: "아래쪽" },
];
export function WindowPlacement({ value, onApply, onClose }: {
  value: Placement; onApply: (next: Placement) => void; onClose: () => void;
}) {
  const { t } = useT();
  const [anchor, setAnchor] = useState(value.anchor);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const root = useRef<HTMLElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = saving ? () => {} : onClose;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const modal = root.current!;
    const unregister = registerFocusModal(modal);
    const controls = () => Array.from(modal.querySelectorAll<HTMLElement>('button:not(:disabled)'));
    modal.querySelector<HTMLElement>('[aria-pressed="true"]')?.focus();
    const key = (event: KeyboardEvent) => {
      if (!ownsDialogFocus(modal)) return;
      if (event.key === "Escape") { if (event.isComposing) return; event.preventDefault(); closeRef.current(); }
      if (event.key === "Tab") {
        const items = controls(), first = items[0], last = items[items.length - 1];
        if (!first) { event.preventDefault(); modal.focus(); }
        else if (event.shiftKey && (document.activeElement === first || !modal.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && (document.activeElement === last || !modal.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
      }
    };
    const focus = (event: FocusEvent) => { if (ownsDialogFocus(modal) && !modal.contains(event.target as Node)) (controls()[0] ?? modal).focus(); };
    document.addEventListener("keydown", key);
    document.addEventListener("focusin", focus);
    return () => {
      document.removeEventListener("keydown", key);
      document.removeEventListener("focusin", focus);
      unregister();
      queueMicrotask(() => { if (previous?.isConnected) previous.focus(); });
    };
  }, []);
  const apply = async () => {
    if (saving) return;
    setSaving(true); setError("");
    try { onApply(await invoke<Placement>("set_window_placement", { anchor })); }
    catch (error) { setError(String(error)); }
    finally { setSaving(false); }
  };
  return <div className="modal-backdrop placement-backdrop" onClick={event => { if (event.target === event.currentTarget && !saving) onClose(); }}>
    <section className="settings placement-dialog" ref={root} role="dialog" aria-modal="true" aria-label={t("자막 창 위치")} tabIndex={-1}>
      <div className="modal-heading"><div><h2>{t("창 위치")}</h2>
</div>
        <button aria-label={t("위치 선택 닫기")} onClick={onClose} disabled={saving}><X size={18} /></button></div>
      <div className="placement-grid" role="group" aria-label={t("정렬할 위치 선택")}>
        {choices.map((choice) => <button key={choice.value} className="placement-choice" title={t(choice.label)} aria-pressed={anchor === choice.value}
          onClick={() => setAnchor(choice.value)} disabled={saving}>
          <span className={`placement-screen ${choice.value}`} aria-hidden="true"><i /></span>
          <span className="placement-label">{t(choice.label)}{choice.value === "right" && <> <small>{t("기본")}</small></>}</span><span className="placement-selected" aria-hidden="true">{anchor===choice.value&&<Check size={16}/>}</span>
        </button>)}
      </div>
      <HelpDisclosure label={t("창 위치 안내")}><p className="permission-note">{t("상단을 드래그해 이동하거나 크기를 조절하면 화면별로 위치와 크기를 기억합니다. 연결했던 화면이 없으면 사용 가능한 화면 안에 복원합니다. 다시 정렬하려면 위치를 고르고 적용해 주세요. 메뉴바와 Dock을 피해 배치합니다.")}</p></HelpDisclosure>
      {error && <p className="form-error" role="alert">{error}</p>}
      <div className="settings-bottom"><button onClick={onClose} disabled={saving}>{value.configured ? t("취소") : t("나중에")}</button>
        <button className="primary" onClick={() => void apply()} disabled={saving}>{saving ? t("적용 중…") : value.configured ? t("위치 적용") : t("이 위치로 시작")}</button></div>
    </section>
  </div>;
}
