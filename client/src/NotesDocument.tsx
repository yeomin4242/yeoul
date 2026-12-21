import React from "react";
import {ActionGroups} from "./ActionGroups";
import {isActionHeading} from "./actionOwners.mjs";
import {Camera,Link2Off,PencilLine,Quote} from "lucide-react";
import {useT} from "./i18n";

type Translate = (ko: string, params?: Record<string, string | number>) => string;

/** Deliberately small Markdown vocabulary. All source text remains React text:
 * HTML, URLs and image syntax never become executable elements. */
function inline(text: string, t: Translate, onReference?: (id: string) => void, available?:ReadonlySet<string>): React.ReactNode[] {
  return text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`|\[(?:C|S|N)\d{6,}\])/g).map((part, index) => {
    if (/^\*\*[^*]+\*\*$/.test(part)) return <strong key={index}>{inline(part.slice(2, -2), t, onReference,available)}</strong>;
    if (/^`[^`\n]+`$/.test(part)) return <code key={index}>{part.slice(1, -1)}</code>;
    if (/^\[(?:C|S|N)\d{6,}\]$/.test(part) && onReference) {
      const id=part.slice(1,-1),missing=available!==undefined&&!available.has(id);
      const Icon=missing?Link2Off:id.startsWith("S")?Camera:id.startsWith("N")?PencilLine:Quote;
      const kind=id.startsWith("S")?t("화면"):id.startsWith("N")?t("메모"):t("원문");
      return <button key={index} className="notes-reference" disabled={missing} title={missing?t("{kind} {id} · 삭제되거나 보관되어 있지 않은 근거입니다.",{kind,id}):t("{kind} 근거 보기 · {id}",{kind,id})} aria-label={missing?t("근거 {id} · 사용할 수 없음",{id}):t("근거 {id}",{id})} onClick={event=>{event.currentTarget.focus();onReference(id);}}><Icon size={16} aria-hidden="true"/><span className="sr-only">{part}</span></button>;
    }
    return part;
  });
}
interface Item { text: string; indent: number; children: Item[] }
function list(items: Item[], t: Translate, onReference?: (id: string) => void,available?:ReadonlySet<string>,ordered=false): React.ReactNode {
  const Tag = ordered ? "ol" : "ul";
  return <Tag>{items.map((item, index) => <li key={index}>{inline(item.text, t, onReference,available)}{item.children.length > 0 && list(item.children, t, onReference,available,ordered)}</li>)}</Tag>;
}
const isBlockBoundary = (line: string) => /^(#{1,3})\s+|^\s*[-*+]\s+|^\s*\d+\.\s+|^>\s?|^\s*(?:---+|___+|\*\*\*+)\s*$/.test(line);
export function NotesDocument({ text, onReference,availableReferences,titleAlreadyShown }: { text: string; onReference?: (id: string) => void;availableReferences?:ReadonlySet<string>;titleAlreadyShown?:string }) {
  const { t } = useT();
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  const firstContent=lines.findIndex(line=>line.trim());
  let actionHeadingLevel:number|undefined;
  for (let index = 0; index < lines.length;) {
    const line = lines[index];
    const heading = /^(#{1,3})\s+(.+)$/.exec(line);
    if (!line.trim()) { index++; continue; }
    if (heading) {
      actionHeadingLevel=isActionHeading(heading[2])?heading[1].length+2:undefined;
      // Suppress only an exact repeated document title; keep every substantive heading.
      if(index===firstContent && heading[1]==="#" && titleAlreadyShown?.trim()===heading[2].trim()) { index++; continue; }
      const Tag = `h${heading[1].length + 1}` as "h2" | "h3" | "h4";
      blocks.push(<Tag key={index}>{inline(heading[2], t, onReference,availableReferences)}</Tag>); index++; continue;
    }
    if (/^\s*(?:---+|___+|\*\*\*+)\s*$/.test(line)) {
      blocks.push(<hr key={index} />); index++; continue;
    }
    if (/^>\s?/.test(line)) {
      const quoteLines: string[] = [], key = index;
      while (index < lines.length && /^>\s?/.test(lines[index])) {
        quoteLines.push(lines[index++].replace(/^>\s?/, ""));
      }
      blocks.push(<blockquote key={key}><p>{inline(quoteLines.join("\n"), t, onReference, availableReferences)}</p></blockquote>);
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line) || /^\s*\d+\.\s+/.test(line)) {
      const ordered = /^\s*\d+\.\s+/.test(line);
      const pattern = ordered ? /^(\s*)\d+\.\s+(.*)$/ : /^(\s*)[-*+]\s+(.*)$/;
      const roots: Item[] = [], stack: Item[] = [];
      const key = index;
      while (index < lines.length) {
        const match = pattern.exec(lines[index]);
        if (!match) {
          if(actionHeadingLevel!==undefined&&!lines[index].trim()){
            let next=index+1;while(next<lines.length&&!lines[next].trim())next++;
            if(pattern.test(lines[next]??'')){index=next;continue;}
          }
          break;
        }
        const item: Item = { indent: match[1].replace(/\t/g, "    ").length, text: match[2], children: [] };
        while (stack.length && stack[stack.length - 1].indent >= item.indent) stack.pop();
        if (stack.length) stack[stack.length - 1].children.push(item); else roots.push(item);
        stack.push(item); index++;
      }
      blocks.push(actionHeadingLevel===undefined?<React.Fragment key={key}>{list(roots,t,onReference,availableReferences,ordered)}</React.Fragment>:<ActionGroups key={key} items={roots} level={actionHeadingLevel} renderItems={items=>list(items,t,onReference,availableReferences,ordered)}/>); continue;
    }
    const paragraph = [line], key = index++;
    while (index < lines.length && lines[index].trim() && !isBlockBoundary(lines[index])) paragraph.push(lines[index++]);
    blocks.push(<p key={key}>{inline(paragraph.join("\n"), t, onReference,availableReferences)}</p>);
  }
  return <div className="notes-document">{blocks}</div>;
}
