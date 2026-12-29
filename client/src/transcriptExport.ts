import { captionParts, type Caption } from "./components/library/types";
import { captionTime } from "./speakers";

function subtitleClock(samples: number, sep: "," | "."): string {
  const safe = Math.max(0, Math.floor(samples));
  const seconds = Math.floor(safe / 16000);
  const remainder = safe % 16000;
  const hh = String(Math.floor(seconds / 3600)).padStart(2, "0");
  const mm = String(Math.floor((seconds % 3600) / 60)).padStart(2, "0");
  const ss = String(seconds % 60).padStart(2, "0");
  const ms = String(Math.floor((remainder * 1000) / 16000)).padStart(3, "0");
  return `${hh}:${mm}:${ss}${sep}${ms}`;
}

export function formatShareMarkdown(
  title: string,
  captions: Caption[],
  speakerLabelOf: (caption: Caption) => string,
): string {
  const lines: string[] = [];
  if (title.trim()) {
    lines.push(`# ${title.trim()}`, "");
  }
  for (const parent of captions) {
    for (const caption of captionParts(parent)) {
      const text = caption.text.trim();
      const translation = (caption.translation ?? "").trim();
      if (!text && !translation) continue;
      const speaker = speakerLabelOf(caption).trim();
      const time = captionTime(caption.start_sample);
      lines.push(`**${speaker}** \`${time}\``);
      if (text) lines.push(text);
      if (translation) lines.push(text ? `> ${translation}` : translation);
      lines.push("");
    }
  }
  return `${lines.join("\n").trimEnd()}\n`;
}

export function formatSubtitles(
  captions: Caption[],
  speakerLabelOf: (caption: Caption) => string,
  format: "srt" | "vtt",
): string {
  const sep = format === "srt" ? "," : ".";
  const out: string[] = format === "vtt" ? ["WEBVTT", ""] : [];
  let cue = 0;
  for (const parent of captions) {
    for (const caption of captionParts(parent)) {
      const text = caption.text.replace(/-->/g, "->").trim();
      const translation = (caption.translation ?? "").replace(/-->/g, "->").trim();
      if (!text && !translation) continue;
      const speaker = speakerLabelOf(caption).replace(/-->/g, "->").trim();
      const body: string[] = [];
      if (text) body.push(speaker ? `[${speaker}] ${text}` : text);
      if (translation) {
        body.push(body.length ? translation : speaker ? `[${speaker}] ${translation}` : translation);
      }
      cue += 1;
      const start = Math.max(0, caption.start_sample);
      const end = Math.max(start + 1600, caption.end_sample);
      if (format === "srt") out.push(String(cue));
      out.push(`${subtitleClock(start, sep)} --> ${subtitleClock(end, sep)}`);
      out.push(...body, "");
    }
  }
  return `${out.join("\n").trimEnd()}\n`;
}

export function sanitizeFilename(title: string, fallback = "transcript"): string {
  const cleaned = title.replace(/[\x00-\x1f\x7f/\\:*?"<>|]/g, "_").trim().replace(/^[. ]+|[. ]+$/g, "");
  return cleaned.slice(0, 80) || fallback;
}

export function triggerTextDownload(filename: string, content: string, mime: string) {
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
