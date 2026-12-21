"""Bounded meeting-local voice continuity; unsaved annotations remain in RAM only."""
import copy
from collections import OrderedDict
from dataclasses import dataclass, field
import re
import time
from .speakers import SpeakerRegistry
from server.storage.annotations import highest_speaker_number
from server.intelligence.live_questions import MeetingEvidence
from server.storage.meetings import storage_call

@dataclass
class MeetingMemory:
    speakers: object
    touched: float
    languages: frozenset
    annotation_scope: str
    annotations: dict = field(default_factory=dict)
    history: list = field(default_factory=list)
    caption_keys: set = field(default_factory=set)
    evidence: object = field(default_factory=MeetingEvidence)
    archive_epoch: object = None

def validate_resume(message):
    if type(message.get('resuming',False)) is not bool:raise ValueError('Invalid resume flag')
    floor=message.get('next_speaker_number',1)
    if type(floor) is not int or not 1<=floor<=1_000_001:raise ValueError('Invalid next speaker number')
    identity=message.get('meeting_id')
    if identity is not None and (not isinstance(identity,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',identity)):
        raise ValueError('Invalid logical meeting identity')
    return identity,floor

class VoiceContinuity:
    def __init__(self,ttl=3600,capacity=16,clock=time.monotonic):
        self.entries=OrderedDict();self.ttl=ttl;self.capacity=capacity;self.clock=clock

    async def attach(self,session,meeting_id,message,library,recovery=None):
        identity,floor=validate_resume(message)
        # A failed archive open must not turn the same requested saved meeting
        # into a different voice namespace on the next connection.
        key=meeting_id or ((identity if message.get('save_transcript') is True else 'memory:'+identity) if identity else None)
        if meeting_id:session.annotation_scope=meeting_id
        now=self.clock()
        for old,value in list(self.entries.items()):
            if now-value.touched>=self.ttl:self.entries.pop(old,None)
        session.archive_voice_epoch=await storage_call(library,'meeting_voice_epoch',meeting_id) if meeting_id else None
        previous=self.entries.get(key) if key else None
        if previous and getattr(previous,'archive_epoch',None)!=session.archive_voice_epoch:previous=None
        if previous and previous.languages!=frozenset(session.languages):raise ValueError('Meeting languages changed during reconnect')
        if previous:
            session.question_evidence=previous.evidence
            session.speakers=previous.speakers
            session.speakers.next_number=max(session.speakers.next_number,floor)
            continuity='resumed'
            if not meeting_id:
                session.annotation_scope=previous.annotation_scope
                session.annotations=copy.deepcopy(previous.annotations)
                session.annotation_history=copy.deepcopy(previous.history)
                session.known_caption_keys=set(previous.caption_keys)
        else:
            highest=0
            session.question_evidence=MeetingEvidence(history_complete=floor==1 and not message.get("resuming",False))
            if meeting_id:
                detail=await storage_call(library,'get',meeting_id)
                from server.pipeline.caption_turns import evidence_captions
                highest=max(max((c.get('speaker_id') or 0 for c in evidence_captions(detail['captions'])),default=0),highest_speaker_number(detail.get('annotations',{})))
                session.question_evidence.history_complete=True
                session.question_evidence.title=detail.get('title') or '현재 회의'
                for caption in detail['captions']:
                    if caption.get('text','').strip():session.question_evidence.add(caption['key'],caption['text'],caption)
                session.question_evidence.notices=list(detail.get('notices',[]))[:20]
                for screen in await storage_call(library,'snapshot_evidence',meeting_id):session.question_evidence.add_screen(screen)
            stored_floor=(await storage_call(library,'transcript_storage',meeting_id)).get('next_speaker_number',1) if meeting_id else 1
            first=max(highest+1,floor,stored_floor);session.speakers=SpeakerRegistry(first)
            continuity='reset' if first>1 else 'new'
            if not meeting_id and key:session.annotation_scope=key if message.get('save_transcript') is True else key+':'+session.speakers.scope
        if not previous and recovery is not None and message.get('resuming') is True and message.get('voice_checkpoint') is not None:
            try:
                registry,scope,annotations,keys=recovery.open(message['voice_checkpoint'],identity,bool(meeting_id),session.languages,floor,message.get('annotation_revision',0),archive_epoch=session.archive_voice_epoch)
                registry.next_number=max(registry.next_number,session.speakers.next_number)
                if meeting_id and scope!=meeting_id:raise ValueError('Saved meeting scope changed')
                session.speakers=registry
                if not meeting_id:
                    session.annotation_scope=scope;session.annotations=annotations;session.annotation_history=[];session.known_caption_keys=keys
                continuity='recovered'
            except (ValueError,TypeError,KeyError,OverflowError):
                session.question_evidence.notices.append('화자 복구 정보가 만료되었거나 현재 회의와 맞지 않아 이전 번호를 재사용하지 않습니다.')
        if key:
            self.entries.pop(key,None)
            self.remember(key,session,meeting_id)
        return key,continuity

    def remember(self,key,session,meeting_id):
        self.entries[key]=MeetingMemory(session.speakers,self.clock(),frozenset(session.languages),session.annotation_scope,
            copy.deepcopy(session.annotations) if not meeting_id else {},
            copy.deepcopy(session.annotation_history) if not meeting_id else [],
            set(session.known_caption_keys) if not meeting_id else set(),
            getattr(session,"question_evidence",MeetingEvidence()),getattr(session,"archive_voice_epoch",None))
        self.entries.move_to_end(key)
        while len(self.entries)>self.capacity:self.entries.popitem(last=False)

    def release(self,key,session,meeting_id,completed):
        if not key:return
        if completed:self.entries.pop(key,None)
        elif key in self.entries:
            evidence=getattr(session,'question_evidence',None)
            notice='재연결 사이에 전사되지 않은 음성이 있을 수 있습니다.'
            if evidence and notice not in evidence.notices:evidence.notices.append(notice)
            self.remember(key,session,meeting_id)
