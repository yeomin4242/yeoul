import {useId,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {ChevronDown,Languages,X} from 'lucide-react';
import {useDialogFocus} from './accessibility';
import {useT} from './i18n';
import {Select} from './ui/Select';
import {languages,normalizeLanguages,type LanguageOptions,type Lang} from './languages';

export function LanguageSelection({value,disabled,onChange}:{value:LanguageOptions;disabled:boolean;onChange:(value:ReturnType<typeof normalizeLanguages>)=>void}){
 const {t}=useT();
 const [open,setOpen]=useState(false);const root=useRef<HTMLElement>(null),button=useRef<HTMLButtonElement>(null);
 const description=useId();
 const choice=normalizeLanguages(value),selected=choice.languages;
 const transcribeOnly=selected.length===1||Boolean(choice.transcriptionOnly);
 const close=()=>setOpen(false);useDialogFocus(root,open,close);
 const change=(patch:Partial<LanguageOptions>)=>onChange(normalizeLanguages({...choice,...patch}));
 const selectedDot=selected.map(x=>languages[x]).join(' · ');
 const summaryTitle=transcribeOnly?t('{languages} · 전사만',{languages:selectedDot}):selectedDot;
 const selectedComma=selected.map(x=>languages[x]).join(', ');
 return <><button ref={button} className="language-selection-trigger" aria-label={t("인식·번역 언어 선택")} aria-describedby={description} aria-haspopup="dialog" aria-expanded={open} disabled={disabled} title={summaryTitle} onClick={event=>{event.currentTarget.focus();setOpen(true);}}><Languages size={18} aria-hidden="true"/><span>{selected.slice(0,2).map(x=>languages[x]).join(' · ')}</span>{selected.length>2&&<span className="language-count">+{selected.length-2}</span>}{transcribeOnly&&<span className="language-mode-badge">{t("전사만")}</span>}<ChevronDown size={16} aria-hidden="true"/></button><span id={description} className="sr-only">{transcribeOnly?t("선택됨: {languages}. 전사만 표시",{languages:selectedComma}):t("선택됨: {languages}. 번역 기본: {target}",{languages:selectedComma,target:languages[choice.translationLanguage]})}</span>
 {open&&createPortal(<div className="modal-backdrop" onClick={event=>{if(event.target===event.currentTarget)close();}}><section ref={root} className="language-dialog" role="dialog" aria-modal="true" aria-labelledby="language-heading"><header><h2 id="language-heading">{t("인식·번역 언어")}</h2><button aria-label={t("언어 선택 닫기")} title={t("닫기")} onClick={close}><X size={20} aria-hidden="true"/></button></header>
  <fieldset><legend>{t("인식할 언어")}</legend><div className="language-choices">{Object.entries(languages).map(([code,name])=>{const language=code as Lang;return <label key={code}><input type="checkbox" checked={selected.includes(language)} disabled={disabled||selected.length===1&&selected[0]===language} onChange={event=>change({languages:event.target.checked?[...selected,language]:selected.filter(x=>x!==language)})}/><span>{name}</span></label>;})}</div></fieldset>
  {selected.length>1?(
   <div className="language-mode-section">
    <span className="language-mode-heading">{t("표시 방식")}</span>
    <div className="language-mode-switch" role="group" aria-label={t("표시 방식")}>
     <button type="button" aria-pressed={!choice.transcriptionOnly} onClick={()=>change({transcriptionOnly:false})}>{t("번역 포함")}</button>
     <button type="button" aria-pressed={Boolean(choice.transcriptionOnly)} onClick={()=>change({transcriptionOnly:true})}>{t("전사만")}</button>
    </div>
    {choice.transcriptionOnly?<p className="language-selection-note language-mode-note">{t("선택한 언어를 자동 감지해 원문 전사만 빠르게 표시합니다.")}</p>:<div className="language-destinations"><label>{t("번역 기본 언어")}<Select aria-label={t("번역 기본 언어")} value={choice.translationLanguage} onChange={event=>change({translationLanguage:event.target.value as Lang})}>{selected.map(code=><option key={code} value={code}>{languages[code]}</option>)}</Select></label><label>{t("기본 언어로 말할 때")}<Select aria-label={t("기본 언어 발언의 번역 언어")} value={choice.fallbackLanguage??''} onChange={event=>change({fallbackLanguage:event.target.value as Lang})}>{selected.filter(code=>code!==choice.translationLanguage).map(code=><option key={code} value={code}>{languages[code]}</option>)}</Select></label></div>}
   </div>
  ):<p className="language-selection-note">{t("전사만 표시합니다.")}</p>}
  <p className="language-selection-note">{t("마이크와 시스템 오디오 모두 선택한 언어를 자동 감지합니다.")}</p><button className="primary language-selection-done" onClick={close}>{t("완료")}</button>
 </section></div>,document.querySelector('main.window')??document.body)}</>;
}
