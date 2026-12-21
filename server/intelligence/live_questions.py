"""Meeting-local, frozen evidence and caption-preemptible questions. Never writes SQLite."""
import asyncio
import copy
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass,field
from server.storage.annotations import presented_speaker
from server.storage.archive import LibraryError
from server.pipeline.caption_turns import decoded_parts,part_key,same_sources
from .questions import pack,extraction,validate_answer

MAX_SCREEN_TIME = 7 * 24 * 3600 * 1000

def screen_selection(value):
    if value == 'all_saved':return 'all_saved'
    valid=(isinstance(value,dict) and set(value)=={'kind','start_ms','end_ms'}
           and value.get('kind')=='elapsed' and type(value.get('start_ms')) is int
           and 0<=value['start_ms']<=MAX_SCREEN_TIME
           and (value.get('end_ms') is None or type(value['end_ms']) is int
                and value['start_ms']<value['end_ms']<=MAX_SCREEN_TIME))
    if not valid:raise LibraryError('화면 시간 구간을 확인해 주세요. 종료 시각은 시작 시각보다 뒤여야 합니다.')
    return copy.deepcopy(value)

@dataclass
class MeetingEvidence:
    captions: dict = field(default_factory=OrderedDict)
    characters: int = 0
    overflow: bool = False
    history_complete: bool = True
    notices: list = field(default_factory=list)
    answers: list = field(default_factory=list)
    title: str = '현재 회의'
    screens: dict = field(default_factory=OrderedDict)
    screen_characters: int = 0
    screen_overflow: bool = False

    def add_screen(self,screen):
        # Called only after archive acknowledgement; images stay in SQLite.
        identity=screen['id']
        if identity in self.screens:return
        text=screen['ocr_text']
        if len(self.screens)>=200 or self.screen_characters+len(text)>4_000_000:
            self.screen_overflow=True;return
        self.screens[identity]=copy.deepcopy({key:screen[key] for key in ('id','ocr_text','captured_at','elapsed_ms')})
        self.screen_characters+=len(text)

    def observe(self,event):
        kind=event['type']
        if kind in ('audio.gap','speaker.reset') and not event.get('initial_alignment'):
            notice='음성 누락 구간이 있습니다.' if kind=='audio.gap' else '연결 이전의 화자 추정이 초기화되었습니다.'
            if notice not in self.notices:self.notices.append(notice)
        if kind=='caption.final' and event.get('status') in ('asr_error','empty_asr','overloaded','deadline_exceeded'):
            notice='확정 원문을 얻지 못한 구간이 있을 수 있습니다.'
            if notice not in self.notices:self.notices.append(notice)
        if kind not in ('source.final','speaker.updated','caption.final'):return
        key=f"{event.get('session_id')}:{event.get('utterance_id')}"
        if key in self.captions:
            if self.captions[key].get('locked'):return
            if kind=='speaker.updated' or kind=='caption.final' and 'speaker_status' in event:
                self.captions[key]['speaker_id']=event.get('speaker_id')
                self.captions[key]['speaker_status']=event.get('speaker_status')
                if kind=='caption.final' and self.captions[key].get('parts'):
                    original=self.captions[key];parts=decoded_parts(event.get('parts'),original['text'],original['start_sample'],original['end_sample'])
                    if same_sources(original['parts'],parts):original['parts']=parts
            if kind=='caption.final':self.captions[key]['locked']=True
            return
        # caption.final can contain a partial ASR fallback; only source.final is authoritative.
        text=event.get('text')
        if kind!='source.final' or not isinstance(text,str) or not text.strip():return
        self.add(key,text,event)

    def add(self,key,text,caption):
        if key in self.captions:return
        if self.characters+len(text)>2_000_000 or len(self.captions)>=20000:
            self.overflow=True;return
        self.captions[key]={k:copy.deepcopy(caption.get(k)) for k in ('language','speaker_id','speaker_status','start_sample','end_sample','source')}
        self.captions[key].update(key=key,text=text,parts=decoded_parts(caption.get('parts'),text,caption.get('start_sample',0),caption.get('end_sample',0)))
        self.characters+=len(text)

    def snapshot(self,scope,annotations,evidence_scope=None,include_notes=None,include_screens=False,screen_scope='all_saved'):
        selection={'kind':'all'} if evidence_scope is None else evidence_scope
        if not isinstance(selection,dict):raise LibraryError('질문 범위를 다시 선택해 주세요.')
        kind=selection.get('kind')
        valid=(kind=='all' and set(selection)=={'kind'} or
               kind=='recent' and set(selection)=={'kind','count'} and type(selection['count']) is int and selection['count'] in (10,30) or
               kind=='from_caption' and set(selection)=={'kind','caption_key'} and isinstance(selection['caption_key'],str) and 0<len(selection['caption_key'])<=200 and '\0' not in selection['caption_key'])
        if not valid:raise LibraryError('질문 범위를 다시 선택해 주세요.')
        if include_notes is None:include_notes=kind=='all'
        if type(include_notes) is not bool:raise LibraryError('내 메모 포함 여부를 확인해 주세요.')
        if type(include_screens) is not bool:raise LibraryError('저장 화면 포함 여부를 확인해 주세요.')
        screen_scope=screen_selection(screen_scope)
        if self.overflow:raise LibraryError('회의 질문의 메모리 한도에 도달했습니다. 일부를 빼고 답하지 않습니다. 저장한 회의는 종료 후 보관함에서 질문해 주세요.')
        if include_screens and self.screen_overflow:raise LibraryError('화면 질문의 메모리 한도에 도달했습니다. 일부 화면을 빼고 답하지 않습니다.')
        # Audio sample clocks restart on reconnect. Keep connection order, then the
        # aligned audio position within each connection, independent of ASR finish order.
        connections={}
        def position(c):
            connection=c['key'].split(':',1)[0]
            if connection not in connections:connections[connection]=len(connections)
            return (connections[connection],c.get('start_sample') or 0)
        parents=sorted(self.captions.values(),key=position);captions=[]
        for c in parents:
            if c.get('parts'):
                for p in c['parts']:
                    child={**c,**p,'key':part_key(c['key'],p['index'])}
                    if c['key'] in annotations['overrides'] and child['key'] not in annotations['overrides']:child['parent_override']=c['key']
                    captions.append(child)
            else:captions.append(c)
        available_count=len(captions)
        if kind=='recent':captions=captions[-selection['count']:]
        elif kind=='from_caption':
            index=next((i for i,c in enumerate(captions) if c['key']==selection['caption_key']),None)
            if index is None:raise LibraryError('선택한 자막을 현재 회의에서 찾지 못했습니다. 자막에서 질문 범위를 다시 선택해 주세요.')
            captions=captions[index:]
        entries=[];total=0
        for c in captions:
            key=c['key'];who=presented_speaker({**c,'key':c.get('parent_override',key)},annotations)
            for start in range(0,len(c['text']),2400):
                entries.append({'id':f'E{len(entries)+1:06d}','meeting_id':scope,'meeting_title':self.title,'kind':'transcript','reference':key,'speaker':{'number':who['effective_speaker_id'],'user_alias':who['speaker_name']},'language':c.get('language'),'text':c['text'][max(0,start-600):start+2400],'start_sample':c.get('start_sample',0),'source':c.get('source')})
            total+=len(c['text'])
        memo=annotations.get('raw_notes','') if include_notes else ''
        for start in range(0,len(memo),2400):
            entries.append({'id':f'E{len(entries)+1:06d}','meeting_id':scope,'meeting_title':self.title,'kind':'personal_note','reference':'N000001','speaker':None,'language':None,'text':memo[max(0,start-600):start+2400]})
        screens=[screen for screen in self.screens.values() if screen['ocr_text'].strip()] if include_screens else []
        if isinstance(screen_scope,dict):
            screens=[screen for screen in screens if screen_scope['start_ms']<=screen['elapsed_ms']
                     and (screen_scope['end_ms'] is None or screen['elapsed_ms']<screen_scope['end_ms'])]
        total+=len(memo)+sum(len(screen['ocr_text']) for screen in screens)
        if total>2_000_000:raise LibraryError('질문할 원문·메모·화면 글자가 2,000,000자를 넘습니다. 화면 포함을 끄거나 발화 범위를 줄여 주세요.')
        for screen in screens:
            text=screen['ocr_text']
            for start in range(0,len(text),2400):
                entries.append({'id':f'E{len(entries)+1:06d}','meeting_id':scope,'meeting_title':self.title,'kind':'screen','reference':screen['id'],'speaker':None,'language':None,'text':text[max(0,start-600):start+2400],'elapsed_ms':screen['elapsed_ms'],'captured_at':screen['captured_at']})
        if not entries:raise LibraryError('선택한 범위에 질문할 확정 원문·메모'+('·저장 화면 글자가' if include_screens else '가')+' 아직 없습니다.')
        metadata={'evidence_scope':copy.deepcopy(selection),'caption_count':len(captions),'available_caption_count':available_count,'includes_personal_notes':bool(memo),'include_notes':include_notes,'include_screens':include_screens,'screen_count':len(screens),'screen_scope':copy.deepcopy(screen_scope) if include_screens else None,'first_caption_key':captions[0]['key'] if captions else None,'last_caption_key':captions[-1]['key'] if captions else None}
        return copy.deepcopy(entries),total,metadata

class SessionChanged(Exception):pass

@dataclass
class LiveRequest:
    identity:str
    session:object
    stopped:bool=False
    inference:object=None

class LiveQuestions:
    def __init__(self,server,timeout=120):
        self.server=server;self.current=None;self.last_live=0.;self.timeout=timeout

    def yield_to_captions(self):
        self.last_live=time.monotonic()
        if self.current and self.current.inference and not self.current.inference.cancelling():self.current.inference.cancel()

    def valid(self,r):
        session,_=self.server.resolve_live_session(session_id=r.session.identity)
        return self.current is r and not r.stopped and session is r.session and not r.session.stopping and not r.session.closed

    async def run(self,value,emit):
        identity=value.get('request_id');question=value.get('question');language=value.get('language','ko')
        if not isinstance(identity,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',identity):raise LibraryError('회의 질문 요청 번호를 확인해 주세요.')
        if not isinstance(question,str) or not question.strip() or len(question)>1500 or '\0' in question or language not in ('ko','en'):raise LibraryError('질문은 1,500자 이내로 입력하고 작성 언어를 확인해 주세요.')
        session,live_meeting=self.server.resolve_live_session(session_id=value.get('session_id'))
        if not session or session.identity!=value.get('session_id') or session.stopping or session.closed:raise LibraryError('현재 연결된 회의에만 질문할 수 있습니다.')
        include_screens=value.get('include_screens',False)
        if type(include_screens) is not bool:raise LibraryError('저장 화면 포함 여부를 확인해 주세요.')
        if include_screens and (not self.server.library or live_meeting!=session.annotation_scope):raise LibraryError('전사를 저장하는 현재 회의의 화면만 참고할 수 있습니다.')
        question=question.strip();memory=session.question_evidence
        entries,total,selection=memory.snapshot(session.annotation_scope,copy.deepcopy(session.annotations),value.get('evidence_scope'),value.get('include_notes'),include_screens,value.get('screen_scope','all_saved'))
        snapshot={'captured_at':time.time(),'history_complete':memory.history_complete,'notices':list(memory.notices),'annotation_revision':session.annotations['revision'],**selection}
        # A narrowed scope must not inherit facts from earlier, broader answers.
        compatible=[a for a in memory.answers if a.get('snapshot',{}).get('evidence_scope',{'kind':'all'})=={'kind':'all'} and a.get('snapshot',{}).get('include_notes',True)==selection['include_notes'] and a.get('snapshot',{}).get('include_screens',False)==include_screens and (not include_screens or a.get('snapshot',{}).get('screen_scope')==selection['screen_scope'])]
        history=[{'question':a['question'],'answer':[i['text'][:400] for i in a['items'][:3]]} for a in compatible[-2:]] if selection['evidence_scope']['kind']=='all' else []
        r=LiveRequest(identity,session);previous=self.current
        if previous:
            previous.stopped=True
            if previous.inference and not previous.inference.cancelling():previous.inference.cancel()
        self.current=r;deadline=time.monotonic()+self.timeout
        chunks=pack(entries);known={e['id']:e for e in entries};processed=0;preemptions=0
        def progress(phase):
            if self.valid(r):emit({'type':'live_question.progress','request_id':identity,'phase':phase,'processed_chunks':processed,'total_chunks':len(chunks),'preemptions':preemptions,'snapshot':snapshot})
        async def infer(material,stage):
            nonlocal preemptions
            while time.monotonic()<deadline:
                if not self.valid(r):raise SessionChanged()
                if not self.server.composer.quiet() or time.monotonic()-self.last_live<.5:
                    await asyncio.sleep(.05);continue
                async with self.server.auxiliary_lock:
                    if not self.valid(r):raise SessionChanged()
                    if not self.server.composer.quiet():continue
                    progress('answering' if stage=='answer' else 'scanning')
                    r.inference=asyncio.create_task(self.server.backend.question(material,question,stage,language,history,live=True))
                    try:return await asyncio.wait_for(asyncio.shield(r.inference),max(.001,deadline-time.monotonic()))
                    except asyncio.CancelledError:
                        # ModelPool.question drains the cancelled worker call before this returns.
                        if asyncio.current_task().cancelling():raise
                        if not self.valid(r):raise SessionChanged()
                        preemptions+=1;progress('waiting')
                    finally:
                        if r.inference and not r.inference.done():
                            if not r.inference.cancelling():r.inference.cancel()
                            await asyncio.shield(asyncio.gather(r.inference,return_exceptions=True))
                        r.inference=None
            raise TimeoutError()
        try:
            progress('waiting')
            await self.server.backend.prepare_summary()
            selected=[]
            if len(chunks)>1:
                for chunk in chunks:
                    selected.extend(extraction(await infer(chunk,'extract'),{e['id']:e for e in chunk}));processed+=1;progress('scanning')
                for _ in range(8):
                    merged={}
                    for s in selected:
                        merged.setdefault(s['id'],[])
                        if s['quote'] not in merged[s['id']]:merged[s['id']].append(s['quote'])
                    reduced_entries=[{**known[i],'text':'\n'.join(quotes)} for i,quotes in merged.items()]
                    if not reduced_entries:chunks=[];break
                    reduced=pack(reduced_entries)
                    if len(reduced)==1:chunks=reduced;break
                    old_size=sum(len(e['text']) for e in reduced_entries)
                    selected=[]
                    for chunk in reduced:selected.extend(extraction(await infer(chunk,'extract'),{e['id']:e for e in chunk}))
                    if sum(len(s['quote']) for s in selected)>=old_size:raise LibraryError('관련 근거가 많아 통합하지 못했습니다. 질문을 구체적으로 적어 주세요.')
                else:raise LibraryError('회의 질문 근거 통합 한도에 도달했습니다.')
            if chunks:
                answer=validate_answer(await infer(chunks[0],'answer'),{e['id']:e for e in chunks[0]})
                for item in answer['items']:
                    for s in item['sources']:
                        original=known[s['id']]
                        if s['quote'] not in original['text']:raise LibraryError('답변 인용이 확정 원문과 다릅니다.')
                        s.update({k:original.get(k) for k in ('start_sample','source','elapsed_ms','captured_at')})
            else:answer={'found':False,'items':[]}
            if not self.valid(r):raise SessionChanged()
            answer.update(id=uuid.uuid4().hex,question=question,language=language,created_at=time.time(),request_id=identity,status='done',snapshot=snapshot,source_characters=total,scanned_chunks=processed or 1,preemptions=preemptions)
            memory.answers=(memory.answers+[copy.deepcopy(answer)])[-20:]
            return answer
        except SessionChanged:return {'request_id':identity,'status':'session_changed' if not r.stopped else 'cancelled'}
        except TimeoutError:return {'request_id':identity,'status':'busy'}
        finally:
            r.stopped=True
            if r.inference:
                if not r.inference.cancelling():r.inference.cancel()
                await asyncio.shield(asyncio.gather(r.inference,return_exceptions=True))
            if self.current is r:self.current=None
