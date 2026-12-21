import React,{useState} from 'react';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it} from 'vitest';
import {LanguageSelection} from './LanguageSelection';
import {normalizeLanguages,translationTarget,type LanguageOptions} from './languages';
afterEach(cleanup);
function Example({disabled=false}:{disabled?:boolean}){const [value,setValue]=useState<LanguageOptions>({languages:['ko','en']});return <LanguageSelection value={value} disabled={disabled} onChange={setValue}/>;}
it('selects one to six languages and requires at least one',()=>{
 render(<Example/>);fireEvent.click(screen.getByRole('button',{name:'인식·번역 언어 선택'}));
 fireEvent.click(screen.getByRole('checkbox',{name:'English'}));expect(screen.getByText('전사만 표시합니다.')).toBeTruthy();expect((screen.getByRole('checkbox',{name:'한국어'}) as HTMLInputElement).disabled).toBe(true);
 for(const name of ['English','Русский','Tiếng Việt','ខ្មែរ','বাংলা'])fireEvent.click(screen.getByRole('checkbox',{name}));
 expect(screen.getAllByRole('checkbox').every(x=>(x as HTMLInputElement).checked)).toBe(true);
 fireEvent.change(screen.getByRole('combobox',{name:'번역 기본 언어'}),{target:{value:'ru'}});
 fireEvent.change(screen.getByRole('combobox',{name:'기본 언어 발언의 번역 언어'}),{target:{value:'bn'}});
 fireEvent.click(screen.getByRole('button',{name:'완료'}));expect(screen.queryByRole('dialog')).toBeNull();
 expect(screen.getByRole('button',{name:'인식·번역 언어 선택'}).textContent).toContain('+4');
});
it('restores focus and prevents language changes during capture',()=>{
 render(<Example/>);const trigger=screen.getByRole('button',{name:'인식·번역 언어 선택'});fireEvent.click(trigger);fireEvent.keyDown(screen.getByRole('dialog'),{key:'Escape'});expect(document.activeElement).toBe(trigger);cleanup();
 render(<Example disabled/>);expect((screen.getByRole('button',{name:'인식·번역 언어 선택'}) as HTMLButtonElement).disabled).toBe(true);
});
it('normalizes removed targets and applies a consistent single output language',()=>{
 expect(normalizeLanguages({languages:['ko'],translationLanguage:'en',fallbackLanguage:'ru'})).toEqual({languages:['ko'],translationLanguage:'ko',fallbackLanguage:null});
 expect(normalizeLanguages({languages:['ko','en'],translationLanguage:'ko',fallbackLanguage:'en',transcriptionOnly:true})).toEqual({languages:['ko','en'],translationLanguage:'ko',fallbackLanguage:'en',transcriptionOnly:true});
 expect(normalizeLanguages({languages:['ko'],transcriptionOnly:true})).toEqual({languages:['ko'],translationLanguage:'ko',fallbackLanguage:null});
 expect(translationTarget('ko',['ko'])).toBeUndefined();expect(translationTarget('en',['ko','en','ru'],'ko','ru')).toBe('ko');expect(translationTarget('ko',['ko','en','ru'],'ko','ru')).toBe('ru');
});
it('toggles multilingual transcription-only mode without disabling language detection',()=>{
 render(<Example/>);
 const trigger=screen.getByRole('button',{name:'인식·번역 언어 선택'});
 expect(trigger.textContent).not.toContain('전사만');
 fireEvent.click(trigger);
 const transcribeOnly=screen.getByRole('button',{name:'전사만'});
 const withTranslation=screen.getByRole('button',{name:'번역 포함'});
 expect(withTranslation.getAttribute('aria-pressed')).toBe('true');
 expect(transcribeOnly.getAttribute('aria-pressed')).toBe('false');
 fireEvent.click(transcribeOnly);
 expect(transcribeOnly.getAttribute('aria-pressed')).toBe('true');
 expect(screen.queryByRole('combobox',{name:'번역 기본 언어'})).toBeNull();
 expect(screen.getByText(/원문 전사만 빠르게 표시합니다/)).toBeTruthy();
 fireEvent.click(screen.getByRole('button',{name:'완료'}));
 expect(trigger.textContent).toContain('전사만');
 fireEvent.click(trigger);
 fireEvent.click(screen.getByRole('button',{name:'번역 포함'}));
 expect(screen.getByRole('combobox',{name:'번역 기본 언어'})).toBeTruthy();
});
