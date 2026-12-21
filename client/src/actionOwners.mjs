/** Derive a view from explicit owner fields; never infer identity from prose. */
const prefix=/(?:^|[;·|]\s*|[—–]\s*|[(（]\s*)(?:\*\*)?(?:담당자|owner|assignee)(?:\*\*)?\s*[:：](?:\*\*)?\s*/giu;
const nextField=/\s*(?:[;·|,]\s*)?(?:\*\*)?(?:기한|due|deadline)(?:\*\*)?\s*[:：]|\s*\[[CSN]\d{6,}\]/iu;
const absent=/^(?:미정|미지정|담당자\s*미정|unknown|tbd|unassigned|not\s+(?:assigned|specified))[.!。]?$/iu;
const citationsOnly=/^(?:\s*\[[CSN]\d{6,}\]\s*)+$/u;

function metadata(text,standalone=false){
  const matches=[...text.matchAll(prefix)];if(matches.length!==1)return;
  const match=matches[0];if(standalone&&match.index!==0)return;
  const first=match.index+match[0].length,rest=text.slice(first),boundary=rest.search(nextField),end=boundary<0?text.length:first+boundary;
  let value=text.slice(first,end).trim();const parenthesized=/^[(（]/u.test(match[0]);
  if(parenthesized)value=value.replace(/[)）]\s*$/u,'').trim();
  if(/^(?:"[^"]+"|“[^“”]+”)$/u.test(value))value=value.slice(1,-1).trim();
  if(/["“”`]/u.test(value))return;
  if(!value||value.length>120||/[\n\r\u0000-\u001f<>\[\]{}*:：]/u.test(value)||!/[\p{L}\p{N}]/u.test(value))return;
  const owner=absent.test(value)?null:value.normalize('NFC').replace(/\s+/gu,' ');
  // Parenthesized fields remain literal: removing only one field could leave
  // punctuation belonging to a due date or organization unbalanced.
  const remaining=parenthesized?text:[text.slice(0,match.index).trimEnd(),text.slice(end).trimStart()].filter(Boolean).join(' ').replace(/^[;·|,]\s*/u,'');
  return {owner,remaining,parenthesized};
}

export function isActionHeading(text){return /^(?:다음\s*할\s*일|할\s*일|후속\s*조치|Next\s+Steps|Action\s+Items|Next\s+Actions)$/iu.test(text.trim());}

export function groupActions(items){
  const groups=new Map();let hasNamedOwner=false;
  for(const item of items){
    const own=metadata(item.text),children=item.children.map(child=>metadata(child.text,true));
    const fields=[own,...children].filter(Boolean),values=new Set(fields.map(field=>field.owner));
    const consistent=values.size===1,owner=consistent?fields[0].owner:null;
    let display=item;
    if(consistent){
      const text=own?own.remaining:item.text;let body=text;const kept=[];
      for(let index=0;index<item.children.length;index++){
        const child=item.children[index],field=children[index];
        if(!field||field.parenthesized){kept.push(child);continue;}
        if(citationsOnly.test(field.remaining)&&!child.children.length){body=[body,field.remaining].filter(Boolean).join(' ');continue;}
        if(field.remaining||child.children.length)kept.push({...child,text:field.remaining});
      }
      // An owner field alone is not an action. Keep its literal source text.
      display=body.trim()?{...item,text:body,children:kept}:item;
    }
    const key=owner===null?'unknown':`owner:${owner}`;
    if(owner!==null)hasNamedOwner=true;
    if(!groups.has(key))groups.set(key,{key,owner,items:[]});
    groups.get(key).items.push(display);
  }
  const result=[...groups.values()];result.sort((a,b)=>Number(a.owner===null)-Number(b.owner===null));
  return {groups:result,hasNamedOwner};
}
