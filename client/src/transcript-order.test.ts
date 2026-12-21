import {describe, expect, it} from 'vitest';
import {initialTranscript, reducer, timeline, type ServerEvent, type Transcript} from './transcript';
function send(s:Transcript, fields:Partial<ServerEvent> & Pick<ServerEvent,'type'>):Transcript {
  return reducer(s,{type:'event',event:{session_id:s.session ?? 'a',event_seq:s.seq+1,source:'mic',utterance_id:'one',start_sample:0,source_revision:1,translation_revision:1,...fields}});
}
describe('ordered caption updates',()=>{
  it('inserts out-of-order captions and preserves arrival order for equal keys',()=>{
    let s=send(initialTranscript,{type:'session.ready'});
    s=send(s,{type:'source.partial',utterance_id:'later',start_sample:100,source:'system',text:'later'});
    s=send(s,{type:'source.partial',utterance_id:'first',start_sample:50,source:'system',text:'first'});
    s=send(s,{type:'source.partial',utterance_id:'second',start_sample:50,source:'system',text:'second'});
    s=send(s,{type:'source.partial',utterance_id:'other',start_sample:50,source:'mic',text:'other'});
    expect(s.paragraphs.map(p=>p.sourceText)).toEqual(['other','first','second','later']);
  });
  it('keeps sorted ties, source-start activity and finalized content when updates arrive',()=>{
    let s=send(initialTranscript,{type:'session.ready'});
    s=send(s,{type:'caption.started',utterance_id:'later',start_sample:32000,source:'system'});
    s=send(s,{type:'caption.started',utterance_id:'mic',start_sample:16000,source:'mic'});
    s=send(s,{type:'caption.started',utterance_id:'system',start_sample:16000,source:'system'});
    expect(s.paragraphs.map(p=>[p.position,p.source])).toEqual([[16000,'mic'],[16000,'system'],[32000,'system']]);
    expect(s.paragraphs.find(p=>p.id.endsWith(':later'))?.speaking).toBe(false);
    s=send(s,{type:'source.final',utterance_id:'mic',start_sample:16000,source:'mic',text:'fixed'});
    const before=s, snapshot=JSON.stringify(s.paragraphs);
    s=send(s,{type:'translation.delta',utterance_id:'mic',start_sample:99999,source:'mic',text:'확정',source_revision:1});
    expect(JSON.stringify(before.paragraphs)).toBe(snapshot);
    expect(s.paragraphs.map(p=>[p.position,p.source])).toEqual([[16000,'mic'],[16000,'system'],[32000,'system']]);
    expect(timeline(s).filter(x=>x.kind==='paragraph').map(x=>x.kind==='paragraph'?x.paragraph.position:0)).toEqual([16000,16000,32000]);
    s=send(s,{type:'caption.final',utterance_id:'mic',source:'mic',source_revision:1,text:'fixed',translation:'완료',status:'ok'});
    s=send(s,{type:'translation.delta',utterance_id:'mic',source:'mic',source_revision:2,translation_revision:2,text:'늦음'});
    expect(s.paragraphs[0].translation).toBe('완료');
  });
  it('keeps previous session ahead of new out-of-order captions after reconnect',()=>{
    let s=send(initialTranscript,{type:'session.ready'});
    s=send(s,{type:'caption.final',utterance_id:'old',start_sample:32000,text:'old',translation:'이전',status:'ok'});
    s=send(s,{type:'session.ready',session_id:'b',event_seq:0});
    s=send(s,{type:'caption.started',session_id:'b',utterance_id:'late',start_sample:5000});
    s=send(s,{type:'caption.started',session_id:'b',utterance_id:'early',start_sample:1000,source:'system'});
    s=send(s,{type:'source.partial',session_id:'b',utterance_id:'early',source:'system',source_revision:2,text:'new'});
    expect(s.paragraphs.map(p=>[p.session,p.position])).toEqual([['a',32000],['b',1000],['b',5000]]);
  });
});
