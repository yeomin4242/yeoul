import React from "react";
import {ArrowUpRight,Camera,FileText,PencilLine} from "lucide-react";

/** Quotes carry the content. Provenance stays available on the action itself. */
export function EvidenceLink({kind,label,meeting,onClick,disabled=false}:{kind:string;label:string;meeting?:string;onClick?:React.MouseEventHandler<HTMLButtonElement>;disabled?:boolean}) {
 const Icon=kind==="screen"?Camera:kind==="personal_note"?PencilLine:FileText;
 const content=<><Icon size={20} aria-hidden="true"/>{meeting&&<span className="evidence-meeting">{meeting}</span>}{onClick&&<ArrowUpRight size={16} aria-hidden="true"/>}</>;
 return onClick?<button className="evidence-link" title={label} aria-label={label} disabled={disabled} onClick={onClick}>{content}</button>:<span className="evidence-kind" role="img" title={label} aria-label={label}>{content}</span>;
}
