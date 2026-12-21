import {RecordingToggle} from "./ui/RecordingToggle";
import React from 'react';
import {UserRound} from 'lucide-react';
import {HelpDisclosure} from './ui/HelpDisclosure';
import {useT} from './i18n';
export interface PersonalContext {enabled:boolean;name:string;role:string;company:string;focus:string}
export const emptyPersonalContext:PersonalContext={enabled:false,name:'',role:'',company:'',focus:''};
export function PersonalContextSettings({value,onChange,locked}:{value:PersonalContext;onChange:(value:PersonalContext)=>void;locked:boolean}){
 const {t}=useT();
 return <details className="personal-context-settings"><summary><UserRound size={20} aria-hidden="true"/>{t('내 정보')}</summary><div>
  <RecordingToggle label={t("회의록 정리에 참고")} shortLabel={t("회의록 정리에 참고")} checked={value.enabled} disabled={locked} onChange={enabled=>onChange({...value,enabled})}><UserRound size={20}/></RecordingToggle>
  {value.enabled&&<div className="personal-context-fields">{([['name','이름',80],['role','역할',120],['company','회사',120]] as const).map(([key,label,limit])=><label key={key}>{t(label)}<input aria-label={t('내 정보 {field}',{field:t(label)})} autoComplete="off" value={value[key]} maxLength={limit} disabled={locked} onChange={e=>onChange({...value,[key]:e.target.value})}/></label>)}<label>{t('관심 주제')}<textarea aria-label={t("내 정보 관심 주제")} maxLength={300} value={value.focus} placeholder={t("예: 기술 결정, 성능 지표, 내가 확인할 일")} disabled={locked} onChange={e=>onChange({...value,focus:e.target.value})}/></label></div>}
  <HelpDisclosure label={t("내 정보 사용 안내")}><p>{t("선택 입력입니다. 설정을 저장하면 이후 전사를 저장하는 회의의 정리에 참고합니다. 회의 시작 시 해당 회의의 사본을 저장하며, 지난 회의의 사본은 바뀌지 않습니다.")}</p><p>{t("목소리의 실명·참석·발언·담당자를 확인하는 정보가 아닙니다. 끄면 이후 회의에는 보내지 않습니다. 현재 설정은 이 Mac에, 사용한 사본은 집 서버의 해당 회의 기록에 저장됩니다.")}</p></HelpDisclosure>
 </div></details>;
}
export function PersonalContextSnapshot({value,label}:{value?:PersonalContext|null;label?:string}){
 const {t}=useT();
 if(!value?.enabled)return null;
 const heading=label!==undefined?t(label):t('회의 시작 때 저장한 내 정보');
 return <details className="personal-context-snapshot"><summary title={heading} aria-label={heading}><UserRound size={20} aria-hidden="true"/><span>{heading}</span></summary><dl>{([['name','이름'],['role','역할'],['company','회사'],['focus','관심 주제']] as const).map(([key,title])=>value[key]&&<React.Fragment key={key}><dt>{t(title)}</dt><dd>{value[key]}</dd></React.Fragment>)}</dl><HelpDisclosure label={t("내 정보 사용 범위")}><p>{t("정리의 관심 주제를 고르는 문맥입니다. 발언·참석·담당자의 근거가 아닙니다.")}</p></HelpDisclosure></details>;
}
