import React,{useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {Maximize,Minus,Plus} from 'lucide-react';
import {useT} from './i18n';
type Size={width:number;height:number};
const dimensions=(width?:number,height?:number):Size|null=>width&&height&&Number.isFinite(width)&&Number.isFinite(height)&&width>0&&height>0&&width<=4096&&height<=4096?{width,height}:null;
export function ScreenImage({src,alt,width,height,onError}:{src:string;alt:string;width?:number;height?:number;onError:()=>void}){
 const {t}=useT();
 const viewport=useRef<HTMLDivElement>(null),help=useId(),anchor=useRef<{x:number;y:number}|null>(null);
 const [natural,setNatural]=useState(()=>dimensions(width,height)),[area,setArea]=useState<Size>({width:640,height:384});
 const [mode,setMode]=useState<'fit'|'original'|'custom'>('fit'),[custom,setCustom]=useState(1),[dragging,setDragging]=useState(false);
 const drag=useRef<{x:number;y:number;left:number;top:number}|null>(null);
 useEffect(()=>{
  if(!dragging)return;
  const move=(event:MouseEvent)=>{const current=drag.current,node=viewport.current;if(!current||!node)return;node.scrollLeft=current.left-(event.clientX-current.x);node.scrollTop=current.top-(event.clientY-current.y);};
  const stop=()=>{drag.current=null;setDragging(false);};
  window.addEventListener('mousemove',move);window.addEventListener('mouseup',stop);
  return()=>{window.removeEventListener('mousemove',move);window.removeEventListener('mouseup',stop);};
 },[dragging]);
 const image=natural??area,fit=Math.min(1,area.width/image.width,area.height/image.height);
 const original=1/fit,max=Math.max(4,original),factor=mode==='fit'?1:mode==='original'?original:Math.min(max,Math.max(1,custom));
 const rendered={width:image.width*fit*factor,height:image.height*fit*factor},stage={width:Math.max(area.width,rendered.width),height:Math.max(area.height,rendered.height)};
 const geometry=useRef({rendered,stage});geometry.current={rendered,stage};
 const remember=()=>{const node=viewport.current;if(!node)return;const {rendered:r,stage:s}=geometry.current;anchor.current={x:(node.scrollLeft+node.clientWidth/2-(s.width-r.width)/2)/r.width,y:(node.scrollTop+node.clientHeight/2-(s.height-r.height)/2)/r.height};};
 useEffect(()=>{setNatural(dimensions(width,height));setMode('fit');setCustom(1);anchor.current=null;},[src,width,height]);
 useLayoutEffect(()=>{
  const node=viewport.current;if(!node)return;
  const measure=()=>{if(node.clientWidth>0&&node.clientHeight>0){remember();setArea(old=>old.width===node.clientWidth&&old.height===node.clientHeight?old:{width:node.clientWidth,height:node.clientHeight});}};
  measure();const observer=typeof ResizeObserver==='undefined'?null:new ResizeObserver(measure);observer?.observe(node);window.addEventListener('resize',measure);
  return()=>{observer?.disconnect();window.removeEventListener('resize',measure);};
 },[]);
 useLayoutEffect(()=>{const node=viewport.current,point=anchor.current;if(!node||!point)return;node.scrollLeft=(stage.width-rendered.width)/2+point.x*rendered.width-node.clientWidth/2;node.scrollTop=(stage.height-rendered.height)/2+point.y*rendered.height-node.clientHeight/2;anchor.current=null;},[rendered.width,rendered.height,stage.width,stage.height]);
 const zoom=(direction:number)=>{remember();const steps=[1,1.5,2,3,4,6,8,12,16,24,32,48,64,max].filter(value=>value<=max).sort((a,b)=>a-b);setCustom(direction>0?steps.find(value=>value>factor+.001)??max:[...steps].reverse().find(value=>value<factor-.001)??1);setMode('custom');};
 const change=(next:'fit'|'original')=>{remember();setMode(next);};
 return <div className="screen-image">
  <div className="screen-image-tools" role="group" aria-label={t("이미지 배율")}>
   <button title={t("이미지 축소 · -")} aria-label={t("이미지 축소")} disabled={!natural} aria-disabled={!natural||factor<=1} onClick={event=>{event.currentTarget.focus();if(factor>1)zoom(-1);}}><Minus size={20} aria-hidden="true"/></button>
   <span role="status" aria-label={t("이미지 배율 {percent}%",{percent:Math.round(fit*factor*100)})}>{Math.round(fit*factor*100)}%</span>
   <button title={t("이미지 확대 · +")} aria-label={t("이미지 확대")} disabled={!natural} aria-disabled={!natural||factor>=max-.001} onClick={event=>{event.currentTarget.focus();if(factor<max-.001)zoom(1);}}><Plus size={20} aria-hidden="true"/></button>
   <button title={t("원본 크기 · 더블클릭")} aria-label={t("이미지 원본 크기")} aria-pressed={mode==='original'} disabled={!natural} onClick={event=>{event.currentTarget.focus();change('original');}}>1:1</button>
   <button title={t("화면에 맞춤 · 0")} aria-label={t("이미지 화면에 맞춤")} aria-pressed={mode==='fit'} onClick={event=>{event.currentTarget.focus();change('fit');}}><Maximize size={20} aria-hidden="true"/></button>
  </div>
  <p className="sr-only" id={help}>{t("확대 후 드래그·방향키·스크롤로 이미지를 이동합니다. +, -, 0 키나 더블클릭으로 배율을 조절할 수 있습니다.")}</p>
  <div ref={viewport} role="region" tabIndex={0} aria-label={t("이미지 이동 영역")} aria-describedby={help} className={`screen-image-viewport${factor>1?' zoomed':''}${dragging?' dragging':''}`} onMouseDown={event=>{if(factor<=1||event.button!==0)return;const node=viewport.current;if(!node)return;drag.current={x:event.clientX,y:event.clientY,left:node.scrollLeft,top:node.scrollTop};setDragging(true);}} onDoubleClick={()=>{if(natural)change(mode==='fit'?'original':'fit');}} onKeyDown={event=>{if(event.metaKey||event.ctrlKey||event.altKey)return;if((event.key==='+'||event.key==='=')&&natural&&factor<max-.001){event.preventDefault();zoom(1);}else if(event.key==='-'&&natural&&factor>1){event.preventDefault();zoom(-1);}else if(event.key==='0'){event.preventDefault();change('fit');}}}>
   <div className="screen-image-stage" style={{width:stage.width,height:stage.height}}><img src={src} alt={alt} draggable={false} style={{width:rendered.width,height:rendered.height}} onLoad={event=>{const size=dimensions(event.currentTarget.naturalWidth,event.currentTarget.naturalHeight);if(size)setNatural(size);}} onError={onError}/></div>
  </div>
 </div>;
}
