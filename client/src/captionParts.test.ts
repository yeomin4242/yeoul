import {describe,it,expect} from 'vitest';
import {readParts,displayParagraphs,CaptionPart} from './captionParts';
import {initialTranscript,reducer,Transcript,ServerEvent,timeline} from './transcript';
import {emptyAnnotations,annotatedSpeaker} from './annotations';
const parts:CaptionPart[]=[{index:0,text:'Yes.',translation:'',start_sample:0,end_sample:4000,speaker_id:1,speaker_status:'matched',status:'translation_pending'},{index:1,text:' Next week.',translation:'',start_sample:6000,end_sample:14000,speaker_id:9,speaker_status:'matched',status:'translation_pending'}];
const text=parts.map(p=>p.text).join('');
function event(s:Transcript,type:string,value:Partial<ServerEvent>={}){return reducer(s,{type:'event',event:{type,session_id:'a',source:'system',utterance_id:'u',event_seq:s.seq+1,start_sample:0,end_sample:16000,source_revision:1,translation_revision:1,...value}});}
function ready(){return event(initialTranscript,'session.ready',{annotation_scope:'meeting'});}
describe('speaker source/translation parts',()=>{
 it('keeps one immutable evidence parent and displays each matching source/translation pair in order',()=>{
  let s=event(ready(),'source.final',{text,parts});const anchor=s.paragraphs[0].id;
  s=event(s,'caption.final',{text,parts:parts.map((p,i)=>({...p,translation:['네.','다음 주에요.'][i],status:'ok'})),translation:'네.\n\n다음 주에요.'});
  expect(s.paragraphs).toHaveLength(1);const rows=displayParagraphs(s.paragraphs);expect(rows).toHaveLength(2);expect(rows[0].id).toBe(anchor);expect(rows.map(p=>p.speakerId)).toEqual([1,9]);expect(rows.map(p=>p.sourceText).join('')).toBe(text);expect(rows[1].translation).toBe('다음 주에요.');expect(rows[1].captionKey).toBe('a:u.part.1');expect(rows[1].parentCaptionKey).toBe('a:u');expect(timeline({...s,paragraphs:rows})).toHaveLength(2);
 });
 it('rejects regressing, stale, wrong-source and post-final part translations',()=>{
  let s=event(ready(),'source.final',{text,parts});s=event(s,'translation.started',{translation_revision:2});s=event(s,'translation.part_delta',{translation_revision:2,part_index:1,text:'다음'});s=event(s,'translation.part_delta',{translation_revision:2,part_index:1,text:'다음 주'});
  for(const value of [{translation_revision:1,text:'stale'},{source_revision:0,text:'old'},{text:'다'},{part_index:4,text:'bad'}])s=event(s,'translation.part_delta',{part_index:1,translation_revision:2,...value});
  expect(s.paragraphs[0].parts?.[1].translation).toBe('다음 주');s=event(s,'caption.final',{translation_revision:2,parts:parts.map(p=>({...p,translation:'complete',status:'ok'})),translation:'complete'});const before=s.paragraphs;s=event(s,'translation.part_delta',{translation_revision:3,part_index:1,text:'late'});expect(s.paragraphs).toEqual(before);
 });
 it('will not rewrite source, clocks or speaker IDs when final translation arrives',()=>{
  let s=event(ready(),'source.final',{text,parts});s=event(s,'caption.final',{text:'changed',parts:parts.map(p=>({...p,speaker_id:90,text:p.text.toUpperCase(),translation:'bad'})),translation:'fallback'});expect(s.paragraphs[0].sourceText).toBe(text);expect(s.paragraphs[0].parts?.map(p=>p.speaker_id)).toEqual([1,9]);
 });
 it('falls back to an ordinary caption for corrupt or unsupported metadata',()=>{
  for(const wrong of [{},parts.slice(0,1),parts.map(p=>({...p,start_sample:-1})),parts.map(p=>({...p,speaker_id:true})),parts.map(p=>({...p,text:'wrong'}))])expect(readParts(wrong,text,0,16000)).toEqual([]);
  expect(displayParagraphs(event(ready(),'caption.final',{text,translation:'plain'}).paragraphs)).toHaveLength(1);
 });
 it('parent corrections inherit, child overrides win and erasing the parent removes all child metadata',()=>{
  const state={...emptyAnnotations(),overrides:{'a:u':5,'a:u.part.1':9},bookmarks:['a:u.part.1']};
  expect(annotatedSpeaker('a:u.part.0',1,'matched',state,'a:u').id).toBe(5);expect(annotatedSpeaker('a:u.part.1',1,'matched',state,'a:u').id).toBe(9);
  let s=event(ready(),'source.final',{text,parts});s={...s,annotations:{meeting:state}};s=reducer(s,{type:'retire_captions',keys:['a:u']});expect(s.paragraphs).toEqual([]);expect(s.annotations?.meeting.overrides).toEqual({});expect(s.annotations?.meeting.bookmarks).toEqual([]);
 });
});

describe('whole caption translation',()=>{
 it('retains independent speaker parts while displaying a single translation',()=>{
  const spans=parts.map(p=>({...p,translation_scope:'caption' as const}));
  let s=event(ready(),'source.final',{text,parts:spans});
  s=event(s,'caption.final',{text,parts:spans.map(p=>({...p,status:'ok'})),translation:'한 문장 번역'});
  const rows=displayParagraphs(s.paragraphs);
  expect(rows).toHaveLength(1);expect(rows[0].translation).toBe('한 문장 번역');
  expect(rows[0].parts?.map(p=>p.speaker_id)).toEqual([1,9]);
  expect(rows[0].parts?.map(p=>p.translation)).toEqual(['','']);
 });
 it('rejects inconsistent translation scopes',()=>{
  expect(readParts([{...parts[0],translation_scope:'caption'},parts[1]],text,0,16000)).toEqual([]);
 });
});
