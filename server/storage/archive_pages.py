"""Bounded archive reads. Signed, scope-bound cursors never mix storage versions."""
import base64
import hashlib
import hmac
import json
import secrets

from .archive import LibraryError, short_text
from .annotations import presented_speaker
from server.pipeline.caption_turns import presented_parts, part_key

CAPTION_WHERE = "(c.source_final=1 OR c.locked=1) AND NOT(c.text='' AND c.status IN ('no_speech','empty_asr'))"
CAPTION_COLUMNS = ('session_id','session_ordinal','source','language','target_language','text','translation','status','start_sample','end_sample','speaker_id','speaker_status','parts')


def list_inputs(query, filters):
    if not isinstance(query, str) or len(query) > 1000:
        raise LibraryError('검색어는 1,000자 이내로 입력해 주세요.')
    filters = {} if filters is None else filters
    if not isinstance(filters, dict) or set(filters)-{'folder','tag','favorite','status','date_from','date_to','sort','trash'}:
        raise LibraryError('검색 필터가 올바르지 않습니다.')
    import math
    for key in ('favorite','trash'):
        if key in filters and type(filters[key]) is not bool:raise LibraryError('필터 상태가 올바르지 않습니다.')
    for key in ('folder','tag'):
        if key in filters:short_text(filters[key],80,True)
    if filters.get('status','') not in ('','recording','completed','interrupted') or filters.get('sort','recent') not in ('recent','oldest','title'):
        raise LibraryError('정렬과 회의 상태 필터를 확인해 주세요.')
    for key in ('date_from','date_to'):
        if key in filters and (type(filters[key]) not in (int,float) or not math.isfinite(filters[key])):raise LibraryError('날짜 범위가 올바르지 않습니다.')
    if filters.get('date_from',-math.inf)>filters.get('date_to',math.inf):raise LibraryError('시작일이 종료일보다 늦습니다.')
    return query.strip().casefold(), filters


def page_size(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise LibraryError('한 번에 불러올 항목은 1~100개입니다.')
    return value


def after(columns, directions, key, inclusive=False):
    """Lexicographic keyset predicate, including mixed sort directions."""
    if not isinstance(key, list) or len(key) != len(columns):raise LibraryError('페이지 위치가 올바르지 않습니다.', 'invalid_cursor')
    clauses, args = [], []
    for i, (column, direction) in enumerate(zip(columns, directions)):
        sign = '>' if direction == 'ASC' else '<'
        if inclusive and i == len(columns)-1:sign += '='
        clauses.append('('+' AND '.join([c+'=?' for c in columns[:i]]+[column+sign+'?'])+')')
        args.extend(key[:i+1])
    return '('+' OR '.join(clauses)+')', args


class PagedArchive:
    def _page_scope(self, value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',',':')).encode()).hexdigest()

    def _page_cursor(self, scope, version, key):
        if not hasattr(self, '_page_key'):self._page_key=secrets.token_bytes(32)
        body=json.dumps({'scope':scope,'version':version,'key':key},separators=(',',':')).encode()
        return base64.urlsafe_b64encode(body+hmac.digest(self._page_key,body,'sha256')).decode()

    def _read_page_cursor(self, token, scope, version):
        try:
            if not isinstance(token,str) or len(token)>4096 or not hasattr(self,'_page_key'):raise ValueError()
            raw=base64.b64decode(token,altchars=b'-_',validate=True);body,signature=raw[:-32],raw[-32:]
            if not hmac.compare_digest(signature,hmac.digest(self._page_key,body,'sha256')):raise ValueError()
            value=json.loads(body)
            if value['scope']!=scope:raise ValueError()
        except (ValueError,TypeError,KeyError):raise LibraryError('페이지 정보가 올바르지 않습니다. 다시 불러와 주세요.','invalid_cursor') from None
        if value['version']!=version:raise LibraryError('기록이 변경되었습니다. 최신 목록을 다시 불러와 주세요.','stale_cursor')
        return value['key']

    def list_page(self, query='', filters=None, cursor=None, limit=50):
        needle,filters=list_inputs(query,filters);limit=page_size(limit);version=self.backup_version()
        scope=self._page_scope(['list',needle,filters]);where=['m.trashed_at IS '+('NOT NULL'if filters.get('trash')else 'NULL')];args=[]
        for key,column in [('folder','folder'),('status','status')]:
            if key in filters and (key=='folder' or filters[key]):where.append('m.'+column+'=?');args.append(filters[key])
        if filters.get('favorite'):where.append('m.favorite=1')
        if filters.get('tag'):
            where.append('EXISTS(SELECT 1 FROM json_each(m.tags) t WHERE casefold(t.value)=?)');args.append(filters['tag'].casefold())
        for key,operator in [('date_from','>='),('date_to','<=')]:
            if key in filters:where.append('m.started_at'+operator+'?');args.append(filters[key])
        if needle:
            def annotation_hit(data):
                a=json.loads(data);return int(any(needle in text.casefold() for text in [a.get('raw_notes',''),' '.join(a.get('aliases',{}).values())]))
            self.db.create_function('api_annotation_hit',1,annotation_hit)
            if len(needle) >= 3 and '\0' not in needle:
                fts_query = '"' + needle.replace('"', '""') + '"'
                where.append(
                    "(m.id IN (SELECT meeting_id FROM meetings_fts WHERE meetings_fts MATCH ?) "
                    "OR m.id IN (SELECT meeting_id FROM captions_fts WHERE captions_fts MATCH ?) "
                    "OR instr(casefold(m.folder||' '||COALESCE((SELECT group_concat(value,' ') FROM json_each(m.tags)),'')),?)>0 "
                    "OR EXISTS(SELECT 1 FROM meeting_annotations a WHERE a.meeting_id=m.id AND api_annotation_hit(a.data)) "
                    "OR EXISTS(SELECT 1 FROM snapshots x WHERE x.meeting_id=m.id AND instr(casefold(x.ocr_text),?)>0))"
                )
                args.extend([fts_query, fts_query, needle, needle])
            else:
                where.append("(instr(casefold(m.title),?)>0 OR instr(casefold(m.folder||' '||COALESCE((SELECT group_concat(value,' ') FROM json_each(m.tags)),'')),?)>0 OR instr(casefold(COALESCE(m.notes,'')),?)>0 OR EXISTS(SELECT 1 FROM captions c WHERE c.meeting_id=m.id AND (instr(casefold(c.text),?)>0 OR instr(casefold(c.translation),?)>0)) OR EXISTS(SELECT 1 FROM meeting_annotations a WHERE a.meeting_id=m.id AND api_annotation_hit(a.data)) OR EXISTS(SELECT 1 FROM snapshots x WHERE x.meeting_id=m.id AND instr(casefold(x.ocr_text),?)>0))")
                args.extend([needle]*6)
        base_condition=' AND '.join(where);base_args=list(args)
        sort=filters.get('sort','recent');columns=['m.started_at','m.id'];directions=['DESC','ASC']if sort=='recent'else ['ASC','ASC']
        if sort=='title':columns=['casefold(m.title)','m.started_at','m.id'];directions=['ASC','DESC','ASC']
        page_condition=base_condition;page_args=list(base_args)
        if cursor is not None:
            clause,values=after(columns,directions,self._read_page_cursor(cursor,scope,version));page_condition+=' AND '+clause;page_args+=values
        order=','.join(c+' '+d for c,d in zip(columns,directions))
        rows=self.db.execute('SELECT m.* FROM meetings m WHERE '+page_condition+' ORDER BY '+order+' LIMIT ?',page_args+[limit+1]).fetchall()
        if cursor is None and len(rows)<=limit:
            total=len(rows)
        else:
            total=self.db.execute('SELECT COUNT(*) FROM meetings m WHERE '+base_condition,base_args).fetchone()[0]
        page_rows=rows[:limit]
        items=self._summaries(page_rows)
        for row,item in zip(page_rows,items):
            if item['notes'] is not None:item['notes']=item['notes'][:180]
            if needle:
                hit=self._search_hit(row,needle)
                if hit:item['match']=hit
        key=None
        if len(rows)>limit:
            last=rows[limit-1];key=([last['title'].casefold()]if sort=='title'else [])+[last['started_at'],last['id']]
        return {'items':items,'next_cursor':self._page_cursor(scope,version,key)if key else None,'source_version':version,'total':total}

    def _present_captions(self, rows, annotations):
        result=[]
        for row in rows:
            c={key:row[key]for key in CAPTION_COLUMNS};c.update(id=f"C{row['row_id']:06d}",key=row['session_id']+':'+row['utterance_id'])
            c.update(presented_speaker(c,annotations));c['parts']=presented_parts(c,annotations);result.append(c)
        return result

    def _review_function(self, annotations):
        marks=set(annotations['bookmarks'])
        def needed(parts,status,parent):
            values=json.loads(parts) or [{'status':status}]
            return int(any(p.get('status')not in ('ok','no_speech','empty_asr')for p in values) or parent in marks or any(part_key(parent,p['index'])in marks for p in values if 'index'in p))
        self.db.create_function('api_review',3,needed)

    def _section_query(self, identity, section, annotations):
        if section in ('captions','review'):
            where="c.meeting_id=? AND "+CAPTION_WHERE
            if section=='review':
                self._review_function(annotations)
                where+=" AND api_review(c.parts,c.status,c.session_id||':'||c.utterance_id)"
            captions='SELECT 0 AS kind,c.row_id AS row_id,s.ordinal AS ordinal,c.start_sample,c.source FROM captions c JOIN sessions s ON s.id=c.session_id WHERE '+where
            if section=='review':
                return captions+' UNION ALL SELECT 1,g.id,s.ordinal,g.start_sample,g.source FROM review_gaps g JOIN sessions s ON s.id=g.session_id WHERE g.meeting_id=?',[identity,identity],['kind','ordinal','start_sample','source','row_id']
            return captions,[identity],['ordinal','start_sample','source','row_id']
        if section=='snapshots':return 'SELECT row_id,captured_at FROM snapshots WHERE meeting_id=?',[identity],['captured_at','row_id']
        if section=='recovered':return 'SELECT segment_id FROM offline_recoveries WHERE meeting_id=?',[identity],['segment_id']
        raise LibraryError('불러올 기록 종류를 확인해 주세요.')

    def meeting_header(self, identity):
        if not isinstance(identity,str):raise LibraryError('회의 식별자가 필요합니다.')
        row=self.db.execute('SELECT * FROM meetings WHERE id=?',(identity,)).fetchone()
        if row is None:raise LibraryError('회의를 찾을 수 없습니다.','not_found')
        result=self._summary(row);result.update(languages=json.loads(row['languages']),notices=json.loads(row['notices']),reference_context=self.meeting_context(identity),personal_context=self.meeting_personal_context(identity),prepared_agenda=self.meeting_preparation(identity),transcript_storage=self.transcript_storage(identity),annotations=self.annotations(identity),recordings=self.recordings(identity))
        sources=self.db.execute('SELECT data FROM note_sources WHERE meeting_id=?',(identity,)).fetchone();result['note_sources']=json.loads(sources[0])if sources else {}
        result.update(captions=[],snapshots=[],review_items=[],recovered_segments=[])
        # Only cite identifiers used by this note; don't download every caption
        # just to distinguish an unloaded reference from a deleted reference.
        import re
        references = set(re.findall(r'\[([CSN][0-9]{6,})\]', result['notes'] or ''))
        available = []
        for reference in sorted(references):
            if reference.startswith('N'):
                exists = reference in result['note_sources']
            elif reference.startswith('C'):
                exists = self.db.execute('SELECT 1 FROM captions c WHERE c.meeting_id=? AND c.row_id=? AND '+CAPTION_WHERE,(identity,int(reference[1:]))).fetchone()
            else:
                exists = self.db.execute('SELECT 1 FROM snapshots WHERE meeting_id=? AND row_id=?',(identity,int(reference[1:]))).fetchone()
            if exists:available.append(reference)
        result['available_references'] = available
        totals={}
        for section in ('captions','snapshots','review','recovered'):
            query,args,_=self._section_query(identity,section,result['annotations']);totals[section]=self.db.execute('SELECT COUNT(*) FROM ('+query+')',args).fetchone()[0]
        result['page_state']={'source_version':self.backup_version(),'totals':totals}
        return result

    def meeting_page(self, identity, section, cursor=None, limit=50, source_version=None, reference=None, at=None):
        limit=page_size(limit)
        if not isinstance(identity,str) or not self.db.execute('SELECT 1 FROM meetings WHERE id=?',(identity,)).fetchone():raise LibraryError('회의를 찾을 수 없습니다.','not_found')
        version=self.backup_version()
        if source_version is not None and source_version!=version:raise LibraryError('기록이 변경되었습니다. 최신 회의를 다시 불러와 주세요.','stale_cursor')
        annotations=self.annotations(identity);query,args,columns=self._section_query(identity,section,annotations);scope=self._page_scope(['meeting',identity,section]);total=self.db.execute('SELECT COUNT(*) FROM ('+query+')',args).fetchone()[0];condition='';key=None
        if cursor is not None:
            if reference is not None or at is not None:raise LibraryError('페이지와 근거 위치는 따로 요청해 주세요.')
            key=self._read_page_cursor(cursor,scope,version)
        if at is not None:
            if (section not in ('captions','snapshots') or reference is not None or not isinstance(at,dict)
                    or set(at)!={'session_id','source','sample'} or not isinstance(at['session_id'],str)
                    or len(at['session_id'])>128 or at['source'] not in ('mic','system')
                    or type(at['sample']) is not int or not 0<=at['sample']<=2**53-1):
                raise LibraryError('재생 위치를 확인해 주세요.')
            if section=='captions':
                found=self.db.execute('SELECT c.row_id FROM captions c WHERE c.meeting_id=? AND c.session_id=? AND c.source=? AND c.start_sample<=? AND c.end_sample>? AND '+CAPTION_WHERE+' ORDER BY c.start_sample DESC,c.row_id DESC LIMIT 1',(identity,at['session_id'],at['source'],at['sample'],at['sample'])).fetchone()
            else:
                found=self.db.execute('SELECT row_id FROM snapshots WHERE meeting_id=? AND session_id=? AND session_sample IS NOT NULL AND session_sample<=? ORDER BY session_sample DESC,row_id DESC LIMIT 1',(identity,at['session_id'],at['sample'])).fetchone()
            if found is None:return {'items':[],'total':total,'source_version':version,'next_cursor':None}
            reference=('C'if section=='captions'else 'S')+f'{found[0]:06d}'
        if reference is not None:
            prefix='S'if section=='snapshots'else 'C'
            import re
            if section not in ('captions','snapshots')or not isinstance(reference,str)or not re.fullmatch(prefix+r'[0-9]{6,}',reference):raise LibraryError('원문 근거 위치를 확인해 주세요.')
            found=self.db.execute('SELECT * FROM ('+query+') WHERE row_id=?',args+[int(reference[1:])]).fetchone()
            if found is None:raise LibraryError('근거를 찾을 수 없습니다.','not_found')
            key=[found[c]for c in columns]
        if key is not None:
            clause,values=after(columns,['ASC']*len(columns),key,inclusive=reference is not None);condition=' WHERE '+clause;args+=values
        rows=self.db.execute('SELECT * FROM ('+query+')'+condition+' ORDER BY '+','.join(columns)+' LIMIT ?',args+[limit+1]).fetchall();items=[]
        for row in rows[:limit]:
            if section in ('captions','review')and (section=='captions'or row['kind']==0):
                raw=self.db.execute('SELECT c.*,s.ordinal AS session_ordinal FROM captions c JOIN sessions s ON s.id=c.session_id WHERE c.meeting_id=? AND c.row_id=?',(identity,row['row_id'])).fetchone();caption=self._present_captions([raw],annotations)[0]
                items.extend(self.review_items(identity,[caption],annotations,include_gaps=False)if section=='review'else [caption])
            elif section=='review':
                gap=self.db.execute('SELECT g.*,s.ordinal AS session_ordinal FROM review_gaps g JOIN sessions s ON s.id=g.session_id WHERE g.meeting_id=? AND g.id=?',(identity,row['row_id'])).fetchone();items.append({**dict(gap),'id':f"G{gap['id']:06d}",'kind':'gap','retry_eligible':False})
            elif section=='snapshots':
                shot=self.db.execute('SELECT row_id,session_id,session_sample,capture_id,captured_at,elapsed_ms,app_name,window_title,substr(ocr_text,1,2000) AS ocr_text,length(ocr_text)>2000 AS ocr_truncated,width,height FROM snapshots WHERE meeting_id=? AND row_id=?',(identity,row['row_id'])).fetchone();items.append({**self._snapshot_metadata(shot),'ocr_truncated':bool(shot['ocr_truncated'])})
            else:items.append(dict(self.db.execute('SELECT segment_id,source,text,language,translation,target_language FROM offline_recoveries WHERE meeting_id=? AND segment_id=?',(identity,row['segment_id'])).fetchone()))
        next_key=[rows[limit-1][c]for c in columns]if len(rows)>limit else None
        return {'items':items,'total':total,'source_version':version,'next_cursor':self._page_cursor(scope,version,next_key)if next_key else None}
