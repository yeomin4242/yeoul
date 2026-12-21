import React,{useId} from 'react';
import {Check,Minus} from 'lucide-react';

/** A full-row native checkbox when named; compact evidence choices stay icon-only. */
export function RecordingToggle({label,shortLabel,description,checked,disabled,onChange,children}:{label:string;shortLabel?:string;description?:string;checked:boolean;disabled?:boolean;onChange:(checked:boolean)=>void;children:React.ReactNode}){
 const descriptionId=useId();
 return <label title={shortLabel?undefined:label} className={`recording-toggle${shortLabel?' recording-toggle-row':''}`} onFocus={event=>{if(shortLabel)event.currentTarget.scrollIntoView?.({block:"nearest",inline:"nearest"});}}>
  <input className="sr-only" type="checkbox" aria-label={label} aria-describedby={description?descriptionId:undefined} checked={checked} disabled={disabled} onChange={event=>onChange(event.target.checked)}/>
  <span className="recording-toggle-icon" aria-hidden="true">{children}</span>
  {shortLabel&&<span className="recording-toggle-copy"><span className="recording-toggle-label" aria-hidden="true">{shortLabel}</span>{description&&<span className="recording-toggle-description" id={descriptionId}>{description}</span>}</span>}
  {shortLabel?<span className="recording-switch" aria-hidden="true"><span className="recording-switch-thumb">{checked&&<Check size={12}/>}</span></span>:<span className="recording-toggle-state" aria-hidden="true">{checked?<Check size={16}/>:<Minus size={16}/>}</span>}
 </label>;
}
