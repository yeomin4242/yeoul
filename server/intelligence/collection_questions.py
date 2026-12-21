"""Server-resolved, chronological archive questions; never silently sample meetings."""
import asyncio
import hashlib
import json
import math
import re
import time
import uuid
from server.storage.archive import LibraryError, short_text
from server.storage.annotations import presented_speaker
from .questions import LIMIT, compact, pack, extraction, validate_answer


def collection_selector(value):
    if not isinstance(value, dict) or set(value)-{'folder','tag','favorite','status','date_from','date_to'}:
        raise LibraryError('전체 질문의 폴더·태그·날짜 범위를 확인해 주세요.')
    result={}
    for key in ('folder','tag'):
        if key in value:result[key]=short_text(value[key],80,True)
    if 'favorite' in value:
        if type(value['favorite']) is not bool:raise LibraryError('즐겨찾기 범위를 확인해 주세요.')
        if value['favorite']:result['favorite']=True
    if value.get('status'):
        if value['status'] not in ('recording','completed','interrupted'):raise LibraryError('회의 상태 범위를 확인해 주세요.')
        result['status']=value['status']
    for key in ('date_from','date_to'):
        if key in value:
            if type(value[key]) not in (int,float) or not math.isfinite(value[key]):raise LibraryError('날짜 범위를 확인해 주세요.')
            result[key]=value[key]
    if result.get('date_from',-math.inf)>result.get('date_to',math.inf):raise LibraryError('시작일이 종료일보다 늦습니다.')
    return result


def collection_key(selector):return 'collection:'+json.dumps(collection_selector(selector),sort_keys=True,ensure_ascii=False,separators=(',',':'))


class CollectionQuestions:
    def _collection_members(self, selector):
        selector=collection_selector(selector)
        # Metadata only: no generated notes, images, translations or transcript bodies.
        members=[];excluded=0
        for row in self.db.execute('SELECT id,title,started_at,status,notices,folder,tags,favorite,trashed_at FROM meetings ORDER BY started_at,id'):
            if 'folder' in selector and row['folder']!=selector['folder']:continue
            if selector.get('tag') and selector['tag'].casefold() not in {t.casefold() for t in json.loads(row['tags'])}:continue
            if selector.get('favorite') and not row['favorite']:continue
            if selector.get('status') and row['status']!=selector['status']:continue
            if not selector.get('date_from',-math.inf)<=row['started_at']<=selector.get('date_to',math.inf):continue
            if row['trashed_at'] is not None or row['status']=='recording':excluded+=1;continue
            members.append({'id':row['id'],'title':row['title'],'recorded_at':row['started_at'],'notices':json.loads(row['notices'])})
        return members,excluded

    def _collection_materials(self, meeting_id):
        annotations=self.annotations(meeting_id)
        for row in self.db.execute('''SELECT c.row_id,c.text,c.language,c.speaker_id,c.session_id,c.utterance_id
            FROM captions c JOIN sessions s ON c.session_id=s.id WHERE c.meeting_id=?
            AND (c.source_final=1 OR c.locked=1) AND trim(c.text)!=''
            ORDER BY s.ordinal,c.start_sample,c.source,c.row_id''',(meeting_id,)):
            speaker=presented_speaker({'key':row['session_id']+':'+row['utterance_id'],'speaker_id':row['speaker_id']},annotations)
            yield {'kind':'transcript','reference':f"C{row['row_id']:06d}",'text':row['text'],'language':row['language'],
                   'speaker':{'number':speaker['effective_speaker_id'],'user_alias':speaker['speaker_name']}}
        for row in self.db.execute("SELECT row_id,ocr_text FROM snapshots WHERE meeting_id=? AND trim(ocr_text)!='' ORDER BY captured_at,row_id",(meeting_id,)):
            yield {'kind':'screen','reference':f"S{row['row_id']:06d}",'text':row['ocr_text'],'language':None,'speaker':None}
        if annotations['raw_notes'].strip():yield {'kind':'personal_note','reference':'N000001','text':annotations['raw_notes'],'language':None,'speaker':None}

    def _collection_snapshot(self, selector):
        members,excluded=self._collection_members(selector)
        digest=hashlib.sha256(collection_key(selector).encode());characters=0;evidence=0
        for member in members:
            digest.update(compact(member).encode())
            for entry in self._collection_materials(member['id']):
                digest.update(compact(entry).encode());characters+=len(entry['text']);evidence+=1
        return {'selector':collection_selector(selector),'fingerprint':digest.hexdigest(),'meeting_count':len(members),
                'source_characters':characters,'evidence_count':evidence,'excluded_count':excluded,
                'first_recorded_at':members[0]['recorded_at'] if members else None,
                'last_recorded_at':members[-1]['recorded_at'] if members else None},members

    def collection_scope(self, selector, fingerprint=None, offset=0):
        if type(offset) is not int or offset<0:raise LibraryError('회의 목록 위치를 확인해 주세요.')
        result,members=self._collection_snapshot(selector)
        if fingerprint is not None and fingerprint!=result['fingerprint']:
            raise LibraryError('질문 범위나 원문이 변경되었습니다. 범위를 다시 확인해 주세요.', 'conflict')
        return {**result,'members':members[offset:offset+50],'next_offset':offset+50 if len(members)>offset+50 else None}

    def validate_collection(self, selector, fingerprint):
        if not isinstance(fingerprint,str) or not re.fullmatch('[a-f0-9]{64}',fingerprint):raise LibraryError('먼저 전체 질문 범위를 확인해 주세요.')
        result,members=self._collection_snapshot(selector)
        if fingerprint!=result['fingerprint']:raise LibraryError('질문 범위나 원문이 변경되었습니다. 범위를 다시 확인해 주세요.', 'conflict')
        if not members or not result['evidence_count']:raise LibraryError('질문할 종료 회의의 확정 원문·화면 글자·메모가 없습니다.')
        return {**result,'members':members}

    def _collection_pages(self, member):
        current=[]
        for material in self._collection_materials(member['id']):
            for position in range(0,len(material['text']),2400):
                entry={**material,'text':material['text'][max(0,position-600):position+2400],
                       'id':f"E_{member['id']}_{material['reference']}_{position}",
                       'meeting_id':member['id'],'meeting_title':member['title'],'recorded_at':member['recorded_at']}
                if len(compact([entry]))>LIMIT:raise LibraryError('질문 근거 항목이 너무 깁니다.')
                if current and len(compact(current+[entry]))>LIMIT:
                    yield current;current=[]
                current.append(entry)
        if current:yield current

    def collection_evidence(self, member, scan_id):
        # Iterator stays on the serialized SQLite owner. Only one material body
        # and one <=6000-character packet are live, even for a very long meeting.
        if not hasattr(self,'_collection_scanners'):self._collection_scanners={}
        iterator=self._collection_scanners.setdefault(scan_id,self._collection_pages(member))
        entries=next(iterator,None)
        if entries is None:self.collection_close_scan(scan_id)
        return {'entries':entries or [],'cursor':scan_id if entries is not None else None}

    def collection_close_scan(self, scan_id):
        iterator=getattr(self,'_collection_scanners',{}).pop(scan_id,None)
        if iterator is not None:iterator.close()

    def collection_scopes(self, cursor=None):
        params=[];having=''
        if cursor is not None:
            if not isinstance(cursor,str):raise LibraryError('이전 질문 범위 위치를 확인해 주세요.')
            row=self.db.execute("SELECT MAX(created_at) AS latest FROM meeting_questions WHERE scope=? AND scope LIKE 'collection:%'",(cursor,)).fetchone()
            if row['latest'] is None:raise LibraryError('범위 목록이 변경되었습니다. 다시 불러와 주세요.')
            having=' HAVING MAX(created_at)<? OR (MAX(created_at)=? AND scope<?)';params=[row['latest'],row['latest'],cursor]
        rows=self.db.execute("SELECT scope,MAX(created_at) AS latest,COUNT(*) AS count FROM meeting_questions WHERE scope LIKE 'collection:%' GROUP BY scope"+having+" ORDER BY latest DESC,scope DESC LIMIT 51",params).fetchall()
        return {'items':[{'selector':json.loads(row['scope'][len('collection:'):]),'last_question_at':row['latest'],'question_count':row['count']} for row in rows[:50]],'next_cursor':rows[49]['scope'] if len(rows)>50 else None}

    def collection_history(self, selector, cursor=None):
        scope=collection_key(selector);params=[scope];condition='scope=?'
        if cursor is not None:
            if not isinstance(cursor,str):raise LibraryError('질문 기록 위치를 확인해 주세요.')
            row=self.db.execute('SELECT created_at,id FROM meeting_questions WHERE scope=? AND id=?',(scope,cursor)).fetchone()
            if row is None:raise LibraryError('질문 기록 위치를 찾을 수 없습니다.', 'not_found')
            condition+=' AND (created_at<? OR (created_at=? AND id<?))';params.extend([row['created_at'],row['created_at'],row['id']])
        rows=self.db.execute('SELECT id,result FROM meeting_questions WHERE '+condition+' ORDER BY created_at DESC,id DESC LIMIT 21',params).fetchall()
        return {'items':[json.loads(row['result']) for row in rows[:20]],'next_cursor':rows[19]['id'] if len(rows)>20 else None}

    def save_collection_question(self, identity, selector, fingerprint, question, language, answer):
        # Recheck inside the same SQLite transaction as the save. No stale result can
        # commit after trash, membership, OCR, memo or speaker corrections change.
        with self.db:
            snapshot=self.validate_collection(selector,fingerprint)
            for item in answer['items']:
                for source in item['sources']:
                    text=next((entry['text'] for entry in self._collection_materials(source['meeting_id']) if entry['reference']==source['reference'] and entry['kind']==source['kind']),None)
                    if text is None or source['quote'] not in text:raise LibraryError('인용이 현재 원문과 일치하지 않습니다. 범위를 다시 확인해 주세요.')
            ids=[m['id'] for m in snapshot['members']]
            result={**answer,'id':identity,'created_at':time.time(),'question':question,'language':language,'meeting_ids':ids,
                    'collection_scope':{k:v for k,v in snapshot.items() if k!='members'}}
            self.db.execute('INSERT INTO meeting_questions VALUES(?,?,?,?,?,?)',(identity,collection_key(selector),question,language,compact(result),result['created_at']))
            self.db.executemany('INSERT INTO question_meetings VALUES(?,?)',((identity,mid) for mid in ids))
        return result


async def ask_collection(library, backend, selector, fingerprint, question, language='ko', prompt_id=None, prompt_revision=None, progress=None):
    from server.storage.meetings import storage_call
    snapshot=await storage_call(library,'validate_collection',selector,fingerprint)
    selector=snapshot['selector'];members=snapshot['members'];prompt_snapshot=None
    if prompt_id is not None:
        prompt_snapshot=await storage_call(library,'resolve_saved_question',prompt_id,prompt_revision,len(members));question=prompt_snapshot['question'];language=prompt_snapshot['language']
    if language not in ('ko','en') or not isinstance(question,str) or not question.strip() or len(question)>1500 or '\0' in question:raise LibraryError('질문은 1,500자 이내로 입력하고 작성 언어를 확인해 주세요.')
    question=question.strip();history=await storage_call(library,'collection_history',selector)
    conversation=[{'question':t['question'],'answer':[i['text'][:400] for i in t['items'][:3]]} for t in reversed(history['items'][:2])]
    scanned=processed=0;selected=[];known={}
    def report(stage, meetings=0):
        if progress:progress({'stage':stage,'processed_meetings':meetings,'total_meetings':len(members),'scanned_chunks':scanned,'processed_characters':processed,'total_characters':snapshot['source_characters']})
    report('preparing');await backend.prepare_summary()
    async def extract(entries):
        return extraction(await backend.question(entries,question,'extract',language,conversation),{e['id']:e for e in entries})
    pending=[];owners={};outstanding={};finished_reading=set();reviewed=0
    async def scan_pending():
        nonlocal pending,scanned,processed,reviewed
        if not pending:return
        entries=pending;pending=[];sources=await extract(entries);scanned+=1
        by_id={e['id']:e for e in entries}
        for source in sources:
            entry=by_id[source['id']];known.setdefault(entry['id'],{**entry,'text':''})
            known[entry['id']]['text']+='\n'+source['quote'];selected.append(source)
        for entry in entries:outstanding[owners.pop(entry['id'])]-=1
        processed+=sum(len(e['text'])-(600 if int(e['id'].rsplit('_',1)[1])>0 else 0) for e in entries)
        while reviewed in finished_reading and outstanding.get(reviewed,0)==0:reviewed+=1
        report('scanning',reviewed)
    for number,member in enumerate(members):
        scan_id=uuid.uuid4().hex
        try:
            while True:
                page=await storage_call(library,'collection_evidence',member,scan_id)
                for entry in page['entries']:
                    if pending and len(compact(pending+[entry]))>LIMIT:await scan_pending()
                    pending.append(entry);owners[entry['id']]=number;outstanding[number]=outstanding.get(number,0)+1
                if page['cursor'] is None:break
            finished_reading.add(number)
            while reviewed in finished_reading and outstanding.get(reviewed,0)==0:reviewed+=1
        finally:
            cleanup=asyncio.create_task(storage_call(library,'collection_close_scan',scan_id))
            cancelled=False
            while not cleanup.done():
                try:await asyncio.shield(cleanup)
                except asyncio.CancelledError:cancelled=True
            cleanup.result()
            if cancelled:raise asyncio.CancelledError
    await scan_pending()
    for _ in range(12):
        merged={}
        for source in selected:
            quotes=merged.setdefault(source['id'],[])
            if source['quote'] not in quotes:quotes.append(source['quote'])
        relevant=[{**known[identity],'text':'\n'.join(quotes)} for identity,quotes in merged.items()]
        chunks=pack(relevant)
        if len(chunks)<=1:break
        report('reducing',len(members));old_size=len(compact(relevant))
        selected=[source for chunk in chunks for source in await extract(chunk)]
        # Release evidence discarded by the model; never keep original bodies.
        kept={source['id'] for source in selected};known={k:v for k,v in known.items() if k in kept}
        if len(compact(selected))>=old_size:raise LibraryError('관련 근거가 많아 통합하지 못했습니다. 질문을 더 구체적으로 적어 주세요. 이전 답변은 유지됩니다.')
    else:raise LibraryError('질문 근거를 통합하지 못했습니다. 질문을 더 구체적으로 적어 주세요.')
    report('answering',len(members))
    answer=validate_answer(await backend.question(chunks[0],question,'answer',language,conversation),{e['id']:e for e in chunks[0]}) if chunks else {'found':False,'items':[]}
    answer.update({'meetings':members,'scanned_chunks':scanned,'source_characters':snapshot['source_characters'],'prompt_snapshot':prompt_snapshot})
    report('saving',len(members));identity=uuid.uuid4().hex
    try:return await storage_call(library,'save_collection_question',identity,selector,fingerprint,question,language,answer)
    except asyncio.CancelledError:
        task=asyncio.create_task(storage_call(library,'rollback_question',identity))
        while not task.done():
            try:await asyncio.shield(task)
            except asyncio.CancelledError:continue
        task.result();raise
