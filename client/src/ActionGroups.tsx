import {useEffect,useId,useState,type ReactNode} from 'react';
import {groupActions,type ActionItem} from './actionOwners.mjs';
import {Select} from './ui/Select';

export function ActionGroups({items,level,renderItems}:{items:ActionItem[];level:number;renderItems:(items:ActionItem[])=>ReactNode}){
 const {groups,hasNamedOwner}=groupActions(items);const [filter,setFilter]=useState('');const id=useId();
 useEffect(()=>{if(filter&&!groups.some(group=>group.key===filter))setFilter('');},[filter,groups]);
 if(!hasNamedOwner)return <>{renderItems(items)}</>;
 const active=groups.some(group=>group.key===filter)?filter:'';
 const Heading=`h${Math.min(6,level)}` as 'h3'|'h4'|'h5'|'h6';
 return <div className="action-groups">
  <div className="action-groups-toolbar">{groups.length>1&&<label className="action-owner-filter" htmlFor={id}><span className="sr-only">할 일 담당자</span><Select id={id} value={active} onChange={event=>setFilter(event.target.value)}><option value="">모든 담당자</option>{groups.map(group=><option key={group.key} value={group.key}>{group.owner??'담당 미정'}</option>)}</Select></label>}
  <p className="action-groups-count" role="status">{groups.filter(group=>!active||group.key===active).reduce((count,group)=>count+group.items.length,0)}개의 할 일</p></div>
  {groups.filter(group=>!active||group.key===active).map(group=><section className="action-owner-group" key={group.key} aria-label={group.owner??'담당 미정'}><header className="action-owner-header"><Heading>{group.owner??'담당 미정'}</Heading><span className="action-owner-count" aria-hidden="true">{group.items.length}</span></header>{renderItems(group.items)}</section>)}
 </div>;
}
