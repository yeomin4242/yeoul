import { t } from "./i18n";

export function speakerLabel(id?: number | null, status?: string) {
  if (typeof id === "number" && Number.isInteger(id) && id > 0) return t("화자 {id}", { id });
  if (status === "mixed") return t("여러 목소리");
  if (status === "unavailable") return t("화자 구분 꺼짐");
  if (status === "uncertain" || status === "insufficient" || status === "capacity") return t("화자 미확인");
  return status === "pending" ? t("화자 확인 중") : t("화자 미확인");
}
export function captionTime(samples: number) {
  const seconds = Math.max(0, Math.floor(samples / 16000));
  return `${Math.floor(seconds / 60).toString().padStart(2, "0")}:${(seconds % 60).toString().padStart(2, "0")}`;
}
