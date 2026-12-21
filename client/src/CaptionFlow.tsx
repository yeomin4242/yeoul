import React,{useLayoutEffect,useRef,useState} from 'react';

// Presentation only: keep the original text, caption IDs and paired translation.
export function twoLineBlocks(text:string,glyphs:{index:number;top:number}[],lineHeight:number):string[]{
 let start=0,top:number|undefined,lines=0;const blocks:string[]=[];
 for(const glyph of glyphs){
  if(top===undefined){top=glyph.top;lines=1;}
  else if(glyph.top-top>lineHeight*.5){lines+=Math.max(1,Math.round((glyph.top-top)/lineHeight));top=glyph.top;}
  if(lines>2&&glyph.index>start){blocks.push(text.slice(start,glyph.index));start=glyph.index;lines=1;}
 }
 blocks.push(text.slice(start));return blocks;
}
export function CaptionFlow({text,renderText}:{text:string;renderText:(text:string)=>React.ReactNode}){
 const host=useRef<HTMLSpanElement>(null),[layout,setLayout]=useState<{text:string;blocks:string[]}>({text,blocks:[text]});
 useLayoutEffect(()=>{
  const node=host.current;if(!node||typeof ResizeObserver==='undefined'||typeof Intl.Segmenter==='undefined')return;
  let disposed=false,last='';
  const measure=()=>{
   if(disposed||!node.isConnected)return;
   const style=getComputedStyle(node),width=node.getBoundingClientRect().width;
   const signature=[width,style.font,style.lineHeight,style.letterSpacing,style.wordSpacing].join(':');
   if(width<=0||signature===last)return;last=signature;
   const probe=document.createElement('span');probe.setAttribute('aria-hidden','true');
   Object.assign(probe.style,{position:'fixed',left:'0',top:'0',width:width+'px',visibility:'hidden',pointerEvents:'none',display:'block',whiteSpace:'pre-line',textWrap:'wrap'});
   probe.textContent=text;node.append(probe);
   try{
    const blocks:string[]=[],graphemes=new Intl.Segmenter(undefined,{granularity:'grapheme'}),words=new Intl.Segmenter(undefined,{granularity:'word'});
    const lineHeight=parseFloat(style.lineHeight)||parseFloat(style.fontSize)*1.5;
    let remaining=text;
    while(remaining){
     probe.textContent=remaining;const source=probe.firstChild;if(!source)break;
     const range=document.createRange(),glyphs:{index:number;top:number}[]=[];let firstTop:number|undefined;
     for(const segment of graphemes.segment(remaining)){
      if(!segment.segment.trim())continue;
      range.setStart(source,segment.index);range.setEnd(source,segment.index+segment.segment.length);
      const rect=Array.from(range.getClientRects()).find(r=>r.width>0&&r.height>0);
      if(!rect)continue;
      if(firstTop===undefined)firstTop=rect.top;
      glyphs.push({index:segment.index,top:rect.top});
      if(rect.top-firstTop>lineHeight*1.5)break;
     }
     let cut=twoLineBlocks(remaining,glyphs,lineHeight)[0].length;
     if(cut<remaining.length){
      let wordStart=0;
      for(const word of words.segment(remaining)){if(word.index>cut)break;if(word.isWordLike)wordStart=word.index;}
      if(wordStart>0&&remaining.slice(0,wordStart).trim())cut=wordStart;
      const tail=remaining.slice(cut).trim();
      if(tail.length<=14&&!/\s/.test(tail))cut=remaining.length;
     }
     blocks.push(remaining.slice(0,cut));remaining=remaining.slice(cut);
    }
    setLayout(old=>old.text===text&&old.blocks.length===blocks.length&&old.blocks.every((b,i)=>b===blocks[i])?old:{text,blocks});
   }finally{probe.remove();}
  };
  measure();const observer=new ResizeObserver(measure);observer.observe(node);
  void document.fonts?.ready.then(()=>{last='';measure();});
  return()=>{disposed=true;observer.disconnect();};
 },[text]);
 const blocks=layout.text===text?layout.blocks:[text];
 return <span className="caption-flow" ref={host}>{blocks.map((block,index)=><span className="caption-flow-block" key={index}>{renderText(block)}</span>)}</span>;
}
