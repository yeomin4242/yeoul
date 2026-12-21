import React from 'react';
import {Clock3,Mic,Monitor,Users,UserRound} from 'lucide-react';
import {AnnotationState,annotatedSpeaker} from './annotations';
import {t,useT} from './i18n';
import type {RecentSpeaker} from './recentSpeakers';
import type {LiveSpeaker} from './transcript';
export function liveSpeakerDescription(activity:LiveSpeaker|RecentSpeaker|undefined,annotations:AnnotationState){
 if(!activity)return '';
 const name=annotatedSpeaker('',activity.id,'matched',annotations).label;
 if('phase' in activity&&activity.phase==='recent')return activity.provisional?t('방금 발화 · {name} · 추정',{name}):t('방금 발화 · {name}',{name});
 if(!activity.active)return '';
 if(activity.overlap)return t('여러 목소리가 겹쳐 말하는 중');
 if(activity.id==null)return t('화자를 확인하는 중');
 return activity.provisional?t('{name} · 추정 · 말하는 중',{name}):t('{name} · 말하는 중',{name});
}
export function LiveSpeakerBadge({activity,source,annotations}:{activity?:LiveSpeaker|RecentSpeaker;source:'mic'|'system';annotations:AnnotationState}){
 useT();
 const recent=activity&&'phase' in activity&&activity.phase==='recent';
 if(!activity||!activity.active&&!recent)return null;
 const person=annotatedSpeaker('',activity.id,'matched',annotations);
 return <span className={`live-source-number${activity.provisional?' provisional':''}${recent?' recent':''}`} title={liveSpeakerDescription(activity,annotations)} aria-hidden="true">{activity.overlap?<Users size={20}/>:activity.id==null?<UserRound size={20}/>:person.id}<span className="live-origin">{recent?<Clock3 size={12}/>:source==='mic'?<Mic size={12}/>:<Monitor size={12}/>}</span></span>;
}
