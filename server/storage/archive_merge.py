"""Reviewed, atomic meeting imports; never copy unrelated global preferences."""
import contextlib
import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from .archive import LibraryError

LIMIT = 1000
OWNED = ('offline_recoveries','review_gaps','sessions','captions','snapshots','meeting_annotations','annotation_history',
         'note_sources','notes_versions','auto_notes_jobs','meeting_contexts','meeting_preparation_uses')
REFERENCE = re.compile(r'\[([CS]\d{6,})\]')


def encoded(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def parsed(value, kind=dict):
    try:
        result=json.loads(value)
    except (ValueError,TypeError,RecursionError) as error:
        raise LibraryError('백업의 연결 정보 형식을 확인할 수 없습니다.') from error
    if not isinstance(result,kind):raise LibraryError('백업의 연결 정보 형식이 올바르지 않습니다.')
    return result


def selections(value):
    if not isinstance(value,list) or not 1<=len(value)<=LIMIT:
        raise LibraryError('가져올 회의를 1~1,000개 선택해 주세요.')
    result={}
    for item in value:
        if not isinstance(item,dict) or set(item)!={'id','action'} or not isinstance(item['id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',item['id']) or item['action'] not in ('import','copy','replace') or item['id'] in result:
            raise LibraryError('가져올 회의와 중복 처리 방법을 확인해 주세요.')
        result[item['id']]=item['action']
    return dict(sorted(result.items()))


class SelectiveMergeManagement:
    @contextlib.contextmanager
    def _merge_source(self,path,manifest):
        self.backup_inspect(path,manifest)
        with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)) as source:
            source.row_factory=sqlite3.Row
            source.execute('PRAGMA trusted_schema=OFF');source.execute('PRAGMA query_only=ON')
            yield source

    def merge_catalog(self,path,manifest,filters=None,offset=0,page_size=50):
        filters={} if filters is None else filters
        if not isinstance(filters,dict) or set(filters)-{'query','folder','trash'} or type(offset) is not int or not 0<=offset<=10_000_000 or type(page_size) is not int or page_size not in (50,1000):
            raise LibraryError('백업 회의 검색 범위를 확인해 주세요.')
        query=filters.get('query','');folder=filters.get('folder');trash=filters.get('trash','all')
        if not isinstance(query,str) or len(query)>200 or folder is not None and (not isinstance(folder,str) or len(folder)>80) or trash not in ('all','exclude','only'):
            raise LibraryError('백업 회의 검색 범위를 확인해 주세요.')
        with self._merge_source(path,manifest) as source:
            source.create_function('casefold',1,lambda s:s.casefold() if s else '',deterministic=True)
            clauses=[];values=[]
            if query:clauses.append('instr(casefold(title),?)>0');values.append(query.casefold())
            if folder is not None:clauses.append('folder=?');values.append(folder)
            if trash!='all':clauses.append('trashed_at IS '+('NOT ' if trash=='only' else '')+'NULL')
            where=' WHERE '+' AND '.join(clauses) if clauses else ''
            total=source.execute('SELECT COUNT(*) FROM meetings'+where,values).fetchone()[0]
            rows=source.execute('SELECT id,title,started_at,folder,trashed_at FROM meetings'+where+' ORDER BY started_at DESC,id LIMIT ? OFFSET ?',[*values,page_size,offset]).fetchall()
            items=[]
            for row in rows:
                current=self.db.execute('SELECT title,started_at,trashed_at FROM meetings WHERE id=?',(row['id'],)).fetchone()
                items.append({**dict(row),'current':dict(current) if current else None})
            folders=[row[0] for row in source.execute('SELECT DISTINCT folder FROM meetings ORDER BY folder LIMIT 1001')]
            return {'items':items,'total':total,'offset':offset,'next_offset':offset+len(rows) if offset+len(rows)<total else None,'folders':folders[:1000],'folders_truncated':len(folders)>1000}

    def _merge_plan(self,source,selection):
        plan=selections(selection);result={'meetings':len(plan),'new':0,'copies':0,'replacements':0,'captions':0,'screens':0,'versions':0,'questions':0,'excluded_questions':0,'preparation_snapshots':0,'affected_current_questions':0,'affected_current_preparations':0}
        replacing=[]
        for identity,action in plan.items():
            row=source.execute('SELECT notes IS NOT NULL AS has_notes,status FROM meetings WHERE id=?',(identity,)).fetchone()
            if row is None or row['status']=='recording':raise LibraryError('선택한 백업 회의를 찾을 수 없거나 기록 중입니다.')
            exists=self.db.execute('SELECT status FROM meetings WHERE id=?',(identity,)).fetchone()
            if action=='import' and exists:raise LibraryError('이미 있는 회의는 건너뛰기·사본 추가·교체 중에서 선택해 주세요.')
            if action=='replace' and not exists:raise LibraryError('교체할 회의가 없습니다. 다시 검토해 주세요.')
            if exists and exists['status']=='recording':raise LibraryError('기록 중인 회의는 교체하거나 복사할 수 없습니다.')
            result[{'import':'new','copy':'copies','replace':'replacements'}[action]]+=1
            if action=='replace':replacing.append(identity)
            from .snapshots import MAX_MEETING_BYTES, MAX_SNAPSHOTS, MAX_IMAGE_BYTES, MAX_THUMBNAIL_BYTES
            count,total=source.execute("SELECT COUNT(*),COALESCE(SUM(length(jpeg)+length(thumbnail)+length(CAST(ocr_text AS BLOB))+length(CAST(app_name AS BLOB))+length(CAST(window_title AS BLOB))),0) FROM snapshots WHERE meeting_id=?",(identity,)).fetchone()
            if count>MAX_SNAPSHOTS or total>MAX_MEETING_BYTES or source.execute('SELECT 1 FROM snapshots WHERE meeting_id=? AND (length(jpeg)>? OR length(thumbnail)>?) LIMIT 1',(identity,MAX_IMAGE_BYTES,MAX_THUMBNAIL_BYTES)).fetchone():raise LibraryError('백업의 회의별 화면 용량 한도를 확인해 주세요.')
            # Check lengths before fetching JSON/blob values into Python memory.
            if source.execute("SELECT 1 FROM meetings WHERE id=? AND (length(CAST(notes AS BLOB))>16777216 OR (notes_format IS NOT NULL AND (length(CAST(notes_format AS BLOB))>16777216 OR json_valid(notes_format)=0)))",(identity,)).fetchone():raise LibraryError('백업의 정리본 형식 또는 크기 한도를 확인해 주세요.')
            for table,field in [('meeting_annotations','data'),('annotation_history','data'),('note_sources','data'),('notes_versions','sources'),('notes_versions','format'),('meeting_contexts','data'),('meeting_preparation_uses','snapshot')]:
                if source.execute(f"SELECT 1 FROM {table} WHERE meeting_id=? AND (length(CAST({field} AS BLOB))>16777216 OR json_valid({field})=0) LIMIT 1",(identity,)).fetchone():raise LibraryError('백업의 연결 정보 형식 또는 크기 한도를 확인해 주세요.')
            for table,key in [('captions','captions'),('snapshots','screens'),('notes_versions','versions'),('meeting_preparation_uses','preparation_snapshots')]:
                result[key]+=source.execute(f'SELECT COUNT(*) FROM {table} WHERE meeting_id=?',(identity,)).fetchone()[0]
            if action=='replace' and row['has_notes']:result['versions']+=1
        questions=set()
        for identity in plan:
            questions.update(r[0] for r in source.execute('SELECT question_id FROM question_meetings WHERE meeting_id=?',(identity,)))
        for q in questions:
            if source.execute("SELECT 1 FROM meeting_questions WHERE id=? AND (length(CAST(result AS BLOB))>16777216 OR json_valid(result)=0)",(q,)).fetchone():raise LibraryError('백업의 질문 이력 형식 또는 크기 한도를 확인해 주세요.')
            members={r[0] for r in source.execute('SELECT meeting_id FROM question_meetings WHERE question_id=?',(q,))}
            result['questions' if members and members<=plan.keys() else 'excluded_questions']+=1
        affected_questions=set();affected_preparations=set()
        for identity in replacing:
            affected_questions.update(r[0] for r in self.db.execute('SELECT question_id FROM question_meetings WHERE meeting_id=?',(identity,)))
            affected_preparations.update(r[0] for r in self.db.execute('SELECT preparation_id FROM preparation_meetings WHERE meeting_id=?',(identity,)))
            affected_preparations.update(r[0] for r in self.db.execute('SELECT id FROM meeting_preparations WHERE started_meeting_id=?',(identity,)))
        result['affected_current_questions']=len(affected_questions);result['affected_current_preparations']=len(affected_preparations)
        return plan,result,questions,affected_questions,affected_preparations

    def merge_preview(self,path,manifest,selection,expected):
        if expected!=self.backup_version():raise LibraryError('검토 중 보관함이 바뀌었습니다. 백업을 다시 검토해 주세요.', 'conflict')
        with self._merge_source(path,manifest) as source:
            plan,summary,*_=self._merge_plan(source,selection)
            return {'selection':[{'id':k,'action':v} for k,v in plan.items()],'summary':summary}

    def merge_commit(self,path,manifest,selection,expected):
        if expected!=self.backup_version():raise LibraryError('검토 중 보관함이 바뀌었습니다. 백업을 다시 검토해 주세요.', 'conflict')
        with self._merge_source(path,manifest) as source:
            plan,summary,questions,affected_questions,affected_preparations=self._merge_plan(source,selection)
            recovery=self.backup_create();recovery_id=uuid.uuid4().hex
            folder=self.path.parent/'recovery'/recovery_id;folder.mkdir(parents=True,mode=0o700)
            import os
            try:
                os.replace(recovery['path'],folder/'archive.sqlite3')
                with open(folder/'manifest.json','x') as out:
                    os.chmod(out.name,0o600);json.dump(recovery['manifest'],out,ensure_ascii=False);out.flush();os.fsync(out.fileno())
            except OSError as error:
                raise LibraryError('병합 전 사본을 저장하지 못했습니다. 기존 기록은 유지됩니다.') from error
            meetings={identity:('import-'+uuid.uuid4().hex if action=='copy' else identity) for identity,action in plan.items()}
            sessions={};keys={};annotation_keys={identity:{} for identity in plan};references={identity:{} for identity in plan};replaced=[];old_revisions={};paused=0
            def note(text,mid):
                if text is None:return None
                return REFERENCE.sub(lambda m:'['+references[mid].get(m[1],'미보관 근거 '+m[1])+']',text)
            def source_map(data,mid):return {references[mid].get(k,'unavailable-'+k if re.fullmatch(r'[CS]\d{6,}',k) else k):v for k,v in parsed(data).items()}
            def annotations(data,mid):
                value=parsed(data)
                if not isinstance(value.get('overrides',{}),dict) or not isinstance(value.get('bookmarks',[]),list):raise LibraryError('백업의 화자 수정 기록 형식을 확인해 주세요.')
                def mapped(key):
                    if not isinstance(key,str):raise LibraryError('백업의 자막 연결 형식을 확인해 주세요.')
                    return annotation_keys[mid].get(key,'unavailable-'+key)
                value['overrides']={mapped(k):v for k,v in value.get('overrides',{}).items()}
                value['bookmarks']=list(dict.fromkeys(mapped(k) for k in value.get('bookmarks',[])))
                return value
            def insert(table,value,omit=()):
                fields=[k for k in value if k not in omit]
                return self.db.execute(f'INSERT INTO {table}('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',[value[k] for k in fields])
            def structured(value,mid=None,parent='',depth=0):
                if depth>32:raise LibraryError('백업의 인용 정보가 너무 깊습니다.')
                if isinstance(value,list):return [structured(v,mid,parent,depth+1) for v in value]
                if not isinstance(value,dict):return value
                context=value.get('meeting_id',mid);result={}
                for k,v in value.items():
                    if k=='meeting_id' and isinstance(v,str):result[k]=meetings.get(v,v)
                    elif k in ('meeting_ids','related_meeting_ids') and isinstance(v,list):result[k]=[meetings.get(x,x) if isinstance(x,str) else x for x in v]
                    elif k=='id' and parent in ('meetings','members','related_meetings') and isinstance(v,str):result[k]=meetings.get(v,v)
                    elif k=='reference' and isinstance(v,str) and value.get('kind') in ('transcript','screen'):
                        result[k]=references.get(context,{}).get(v,'unavailable-'+v)
                    elif k in ('caption_key','first_caption_key','last_caption_key') and isinstance(v,str):result[k]=keys.get(v,'unavailable-'+v)
                    else:result[k]=structured(v,context,k,depth+1)
                return result
            try:
                self.retention_pause_for_import()
                with self.db:
                    for q in affected_questions:self.db.execute('DELETE FROM meeting_questions WHERE id=?',(q,))
                    for p in affected_preparations:
                        self.db.execute("UPDATE meeting_preparations SET brief=NULL,source_hash='',revision=revision+1,started_meeting_id=CASE WHEN started_meeting_id IN (SELECT value FROM json_each(?)) THEN NULL ELSE started_meeting_id END,notice='참고 회의가 백업 내용으로 교체되었습니다. 준비 연결과 근거를 다시 확인해 주세요.' WHERE id=?",(encoded([k for k,a in plan.items() if a=='replace']),p))
                    for mid,action in plan.items():
                        value=dict(source.execute('SELECT * FROM meetings WHERE id=?',(mid,)).fetchone());value['id']=meetings[mid]
                        if action=='copy':value['title']=value['title'][:197]+' 사본'
                        if action=='replace':
                            old=self.db.execute('SELECT metadata_revision,notes_revision FROM meetings WHERE id=?',(mid,)).fetchone()
                            old_annotation=self.db.execute('SELECT revision FROM meeting_annotations WHERE meeting_id=?',(mid,)).fetchone()
                            old_revisions[mid]=old_annotation[0] if old_annotation else 0
                            value['metadata_revision']=max(old['metadata_revision'],value['metadata_revision'])+1
                            value['notes_revision']=max(old['notes_revision'],value['notes_revision'])+1
                            for table in reversed(OWNED):self.db.execute(f'DELETE FROM {table} WHERE meeting_id=?',(mid,))
                            self.db.execute('UPDATE meetings SET '+','.join(k+'=?' for k in value if k!='id')+' WHERE id=?',[v for k,v in value.items() if k!='id']+[mid]);replaced.append(mid)
                        else:insert('meetings',value)
                    for mid in plan:
                        own_sessions=set()
                        for row in source.execute('SELECT * FROM sessions WHERE meeting_id=? ORDER BY ordinal,id',(mid,)):
                            value=dict(row);own_sessions.add(row['id']);sessions[row['id']]='import-'+uuid.uuid4().hex;value.update(id=sessions[row['id']],meeting_id=meetings[mid]);insert('sessions',value)
                        for table,prefix in [('captions','C'),('snapshots','S')]:
                            for row in source.execute(f'SELECT * FROM {table} WHERE meeting_id=? ORDER BY row_id',(mid,)):
                                value=dict(row);old_id=value['row_id'];old_session=value['session_id']
                                if old_session not in own_sessions:raise LibraryError('백업 자막·화면의 회의 연결이 다릅니다.')
                                value.update(meeting_id=meetings[mid],session_id=sessions[old_session])
                                if table=='snapshots':
                                    import base64
                                    from .snapshots import validate_snapshot
                                    value['capture_id']=uuid.uuid4().hex
                                    validate_snapshot({**value,'jpeg_base64':base64.b64encode(value['jpeg']).decode(),'thumbnail_base64':base64.b64encode(value['thumbnail']).decode()})
                                else:
                                    old_key=old_session+':'+row['utterance_id'];new_key=sessions[old_session]+':'+row['utterance_id']
                                    keys[old_key]=new_key;annotation_keys[mid][old_key]=new_key;annotation_keys[mid][f'C{old_id:06d}']=new_key
                                    from server.pipeline.caption_turns import decoded_parts,part_key
                                    for part in decoded_parts(value.get('parts'),value['text'],value['start_sample'],value['end_sample']):
                                        old_part,new_part=part_key(old_key,part['index']),part_key(new_key,part['index']);keys[old_part]=new_part;annotation_keys[mid][old_part]=new_part
                                cur=insert(table,value,('row_id',));references[mid][f'{prefix}{old_id:06d}']=f'{prefix}{cur.lastrowid:06d}'
                    if source.execute("SELECT 1 FROM sqlite_master WHERE name='audio_tracks'").fetchone():
                        for mid in plan:
                            for row in source.execute('SELECT * FROM audio_tracks WHERE meeting_id=?',(mid,)):
                                value=dict(row)
                                if value['session_id'] not in sessions:raise LibraryError('백업 음성의 회의 연결이 다릅니다.')
                                old_track=value['id'];value.update(session_id=sessions[value['session_id']],meeting_id=meetings[mid])
                                value['id']=value['session_id']+':'+value['source'];insert('audio_tracks',value)
                                for block in source.execute('SELECT * FROM audio_chunks WHERE track_id=? ORDER BY start_sample',(old_track,)):
                                    insert('audio_chunks',{**dict(block),'track_id':value['id']})
                    for mid in plan:
                        if source.execute("SELECT 1 FROM sqlite_master WHERE name='review_gaps'").fetchone():
                            for row in source.execute('SELECT * FROM review_gaps WHERE meeting_id=?',(mid,)):
                                value=dict(row)
                                if value['session_id'] not in sessions:raise LibraryError('검토 누락 근거의 연결이 다릅니다.')
                                value.update(meeting_id=meetings[mid],session_id=sessions[value['session_id']]);insert('review_gaps',value,('id',))
                        if source.execute("SELECT 1 FROM sqlite_master WHERE name='offline_recoveries'").fetchone():
                            for row in source.execute('SELECT * FROM offline_recoveries WHERE meeting_id=?',(mid,)):
                                insert('offline_recoveries',{**dict(row),'meeting_id':meetings[mid]})
                        if source.execute("SELECT 1 FROM sqlite_master WHERE name='review_translations'").fetchone():
                            from .review import source_hash
                            for row in source.execute('SELECT r.* FROM review_translations r JOIN captions c ON c.row_id=r.caption_row WHERE c.meeting_id=?',(mid,)):
                                mapped=references[mid].get(f"C{row['caption_row']:06d}")
                                if mapped:
                                    # Annotations are presentation-only; retry hash includes source parts,
                                    # so defer recalculation until imported annotation links are available.
                                    insert('review_translations',{'caption_row':int(mapped[1:]),'source_hash':row['source_hash'],'translation':row['translation']})
                    for mid,action in plan.items():
                        row=source.execute('SELECT notes FROM meetings WHERE id=?',(mid,)).fetchone()
                        self.db.execute('UPDATE meetings SET notes=? WHERE id=?',(note(row['notes'],mid),meetings[mid]))
                        for table in ['meeting_annotations','annotation_history','note_sources','notes_versions','auto_notes_jobs','meeting_contexts','meeting_preparation_uses']:
                            for row in source.execute(f'SELECT * FROM {table} WHERE meeting_id=?',(mid,)):
                                value=dict(row);value['meeting_id']=meetings[mid]
                                if table in ('meeting_annotations','annotation_history'):
                                    data=annotations(row['data'],mid)
                                    if table=='meeting_annotations' and action=='replace':value['revision']=max(old_revisions[mid],value['revision'])+1;data['revision']=value['revision']
                                    value['data']=encoded(data)
                                elif table=='note_sources':value['data']=encoded(source_map(row['data'],mid))
                                elif table=='notes_versions':value['notes']=note(row['notes'],mid);value['sources']=encoded(source_map(row['sources'],mid))
                                elif table=='auto_notes_jobs' and value['state'] in ('queued','running','awaiting'):
                                    value.update(state='cancelled',error='백업 병합 후 직접 재시도해 주세요.',revision=value['revision']+1);paused+=1
                                elif table=='meeting_preparation_uses':
                                    value['preparation_id']=None;value['snapshot']=encoded(structured(parsed(row['snapshot']),mid))
                                insert(table,value,('id',) if table=='notes_versions' else ())
                        if action=='replace':
                            if not self.db.execute('SELECT 1 FROM meeting_annotations WHERE meeting_id=?',(mid,)).fetchone():
                                from .annotations import empty_annotations
                                state={**empty_annotations(),'revision':old_revisions[mid]+1}
                                insert('meeting_annotations',{'meeting_id':mid,'revision':state['revision'],'data':encoded(state)})
                            current=self.db.execute('SELECT * FROM meetings WHERE id=?',(mid,)).fetchone()
                            if current['notes'] is not None:
                                saved=self.db.execute('SELECT data FROM note_sources WHERE meeting_id=?',(mid,)).fetchone()
                                insert('notes_versions',{'meeting_id':mid,'revision':current['notes_revision'],'created_at':time.time(),'reason':'백업 병합','notes':current['notes'],'sources':saved[0] if saved else '{}','format':current['notes_format']})
                    for q in sorted(questions):
                        members={r[0] for r in source.execute('SELECT meeting_id FROM question_meetings WHERE question_id=?',(q,))}
                        if not members or not members<=plan.keys():continue
                        row=source.execute('SELECT * FROM meeting_questions WHERE id=?',(q,)).fetchone();value=dict(row);new_id='import-'+uuid.uuid4().hex;result=structured(parsed(row['result']));result['id']=new_id
                        value.update(id=new_id,result=encoded(result))
                        if not row['scope'].startswith('collection:'):value['scope']=json.dumps(sorted(meetings[m] for m in members))
                        insert('meeting_questions',value)
                        self.db.executemany('INSERT INTO question_meetings VALUES(?,?)',[(new_id,meetings[m]) for m in sorted(members)])
                    from .review import source_hash
                    for mid in meetings.values():
                        for caption in self.get(mid)['captions']:
                            self.db.execute('UPDATE review_translations SET source_hash=? WHERE caption_row=?',(source_hash(caption),int(caption['id'][1:])))
                    from server.intelligence.meeting_context import rotate_voice_epochs
                    rotate_voice_epochs(self.db,list(meetings.values()))
                    if self.db.execute('PRAGMA foreign_key_check').fetchone():raise LibraryError('병합한 기록의 연결을 확인하지 못했습니다.')
            except (sqlite3.Error,ValueError,TypeError,KeyError,RecursionError) as error:
                raise LibraryError('선택한 회의를 병합하지 못했습니다. 기존 기록은 유지되며 병합 전 사본도 확인할 수 있습니다.') from error
            self._backup_nonce=uuid.uuid4().hex
            return {'merged':True,'recovery_id':recovery_id,'summary':summary,'paused_jobs':paused,'replaced_ids':replaced,'meeting_ids':[meetings[k] for k in plan]}
