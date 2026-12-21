import React, { useRef } from "react";
import { X } from "lucide-react";
import { useDialogFocus } from "../accessibility";
import { useT } from "../i18n";

const shortcutSections: { title: string; items: [string, string][] }[] = [
  {
    title: "전역 · 탐색",
    items: [
      ["⌘ K", "명령 찾기"],
      ["⌘ L", "회의록 보관함"],
      ["⌘ ,", "설정 열기"],
      ["⌘ /", "키보드 단축키 보기"],
      ["⌘ + / − / 0", "글자 크기 조절 · 초기화"],
    ],
  },
  {
    title: "실시간 회의",
    items: [
      ["⌘ Enter", "회의 제목 입력 후 자막 시작"],
      ["⌘ F", "자막 검색 (Enter / ⇧Enter 이동)"],
      ["⇧⌘ M", "마이크 켜기 · 끄기"],
      ["⇧⌘ P", "자막 일시 정지 · 다시 시작"],
    ],
  },
  {
    title: "보관함 · 편집",
    items: [
      ["⌘ F", "목록 · 준비 · 전사 검색"],
      ["↑ / ↓", "보관함 목록 이동"],
      ["⌘ [", "회의 상세에서 목록으로"],
      ["⌘ S", "설정 · 메모 · 회의록 · 준비 저장"],
      ["⌘ P", "회의록 인쇄 · PDF 저장"],
    ],
  },
  {
    title: "음성 · 공유 화면",
    items: [
      ["Space", "음성 재생 · 일시 정지"],
      ["← / →", "음성 ±5초 이동"],
      ["[ / ]", "음성 ±30초 구간 이동"],
      ["+ / − / 0", "화면 확대 · 축소 · 맞춤 (더블클릭 1:1)"],
    ],
  },
];

export function ShortcutsModal({ onClose }: { onClose: () => void }) {
  const { t } = useT();
  const root = useRef<HTMLElement>(null);
  useDialogFocus(root, true, onClose);
  return (
    <div
      className="modal-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={root}
        tabIndex={-1}
        className="settings shortcuts-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t("키보드 단축키")}
      >
        <div className="modal-heading">
          <div>
            <h2>{t("키보드 단축키")}</h2>
          </div>
          <button
            type="button"
            aria-label={t("단축키 안내 닫기")}
            title={t("닫기 · Esc")}
            onClick={onClose}
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>
        <div className="shortcuts-content">
          {shortcutSections.map((section) => (
            <section key={section.title} className="shortcuts-group">
              <h3>{t(section.title)}</h3>
              <dl>
                {section.items.map(([keys, desc]) => (
                  <div key={keys + desc} className="shortcuts-row">
                    <dt>{t(desc)}</dt>
                    <dd>
                      <kbd>{keys}</kbd>
                    </dd>
                  </div>
                ))}
              </dl>
            </section>
          ))}
        </div>
      </section>
    </div>
  );
}
