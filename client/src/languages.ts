export const languages={ko:'한국어',en:'English',ru:'Русский',vi:'Tiếng Việt',km:'ខ្មែរ',bn:'বাংলা'};
export type Lang=keyof typeof languages;
export interface LanguageOptions {languages:Lang[];translationLanguage?:Lang|null;fallbackLanguage?:Lang|null;transcriptionOnly?:boolean}
export function normalizeLanguages(value:LanguageOptions){
 const selected=[...new Set(value.languages)].filter(language=>language in languages);
 if(!selected.length)selected.push('ko');
 const primary=value.translationLanguage&&selected.includes(value.translationLanguage)?value.translationLanguage:selected[0];
 const others=selected.filter(language=>language!==primary);
 const fallback=value.fallbackLanguage&&others.includes(value.fallbackLanguage)?value.fallbackLanguage:others[0]??null;
 return {languages:selected,translationLanguage:primary,fallbackLanguage:fallback,...(value.transcriptionOnly&&selected.length>1?{transcriptionOnly:true}:{})};
}
export function translationTarget(source:string,selected:string[],primary?:string|null,fallback?:string|null){
 if(selected.length<2)return undefined;
 const base=primary&&selected.includes(primary)?primary:selected[0];
 return source===base?(fallback&&selected.includes(fallback)&&fallback!==base?fallback:selected.find(language=>language!==base)):base;
}
