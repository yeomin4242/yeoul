"""Read-only portable meeting snapshots. No models, audio, images or credentials."""
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import re
import time
from .archive import LibraryError
from server.pipeline.caption_turns import evidence_captions

MAX_EXPORT_BYTES = 16 * 1024 * 1024
OPTIONS = {'notes', 'transcript', 'memo', 'screens'}
FORMATS = {'markdown': ('md','text/markdown'), 'share_markdown': ('md','text/markdown'), 'text': ('txt','text/plain'),
           'json': ('json','application/json'), 'csv': ('csv','text/csv'),
           'srt': ('srt','application/x-subrip'), 'vtt': ('vtt','text/vtt')}


def timestamp(samples):
    seconds, remainder = divmod(max(0,samples),16000)
    return f'{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}.{remainder*1000//16000:03d}'


def subtitle_timestamp(samples, sep=','):
    return timestamp(samples).replace('.', sep)


def plain_block(text):
    # A spoken/code fragment cannot terminate its own plain-text fence.
    fence = '`' * max(3, max((len(m[0])+1 for m in re.finditer(r'`+', text)), default=3))
    return f'{fence}text\n{text}\n{fence}'


def csv_cell(value):
    text = '' if value is None else str(value)
    # Quoting alone does not stop spreadsheet formula evaluation.
    return "'"+text if text.lstrip().startswith(('=','+','-','@','＝','＋','－','＠')) or text.startswith(('\t','\r')) else text


def render_export(data, format):
    m = data['meeting']; notes = data['notes']; caps = data['captions']; screens = data['screens']
    if format == 'json': return json.dumps(data, ensure_ascii=False, indent=2)+'\n'
    expanded=[]
    for parent in caps:
        expanded.extend(evidence_captions([parent]))
        if parent.get('parts') and all(p.get('translation_scope')=='caption' for p in parent['parts']) and parent.get('translation'):
            # The translation belongs to the complete source, not to the last speaker.
            expanded.append({**parent, 'parts':[], 'text':'', 'speaker_id':None,
                'effective_speaker_id':None, 'speaker_label':'전체 원문 번역',
                'speaker_status':'uncertain', 'speaker_corrected':False,
                'bookmarked':False, '_whole_translation':True})
    caps=expanded
    if format in ('srt', 'vtt'):
        sep = ',' if format == 'srt' else '.'
        out_lines = ['WEBVTT', ''] if format == 'vtt' else []
        cue_index = 0
        for c in caps:
            body_parts = []
            text = (c.get('text') or '').replace('-->', '->').strip()
            translation = (c.get('translation') or '').replace('-->', '->').strip()
            speaker = (c.get('speaker_label') or '').replace('-->', '->').strip()
            if text:
                body_parts.append(f'[{speaker}] {text}' if speaker else text)
            if translation:
                body_parts.append(translation if body_parts else (f'[{speaker}] {translation}' if speaker else translation))
            if not body_parts:
                continue
            cue_index += 1
            start_s = max(0, int(c.get('start_sample') or 0))
            end_s = max(start_s + 1600, int(c.get('end_sample') or 0))
            if format == 'srt':
                out_lines.append(str(cue_index))
            out_lines.append(f'{subtitle_timestamp(start_s, sep)} --> {subtitle_timestamp(end_s, sep)}')
            out_lines.extend(body_parts)
            out_lines.append('')
        return '\n'.join(out_lines).rstrip() + '\n'
    if format == 'share_markdown':
        dt = datetime.fromtimestamp(m['started_at'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        out = [f"# {m['title']}", '', f"> {dt} · {' ↔ '.join(m['languages'])}", '']
        if notes is not None:
            out.extend(['## 회의록', '', notes['text'].strip(), ''])
        if caps:
            out.extend(['## 전사', ''])
            for c in caps:
                start_total = max(0, int(c.get('start_sample') or 0)) // 16000
                clock = f'{start_total // 60:02d}:{start_total % 60:02d}' if start_total < 3600 else f'{start_total // 3600:02d}:{start_total % 3600 // 60:02d}:{start_total % 60:02d}'
                speaker = (c.get('speaker_label') or '화자 미확인').strip()
                mark = ' · 중요' if c.get('bookmarked') else ''
                out.append(f"**{speaker}** `{clock}`{mark}")
                text = (c.get('text') or '').strip()
                translation = (c.get('translation') or '').strip()
                if text:
                    out.append(text)
                if translation:
                    out.append(f"> {translation}" if text else translation)
                out.append('')
        if data['personal_memo'] is not None and data['personal_memo'].strip():
            out.extend(['## 개인 메모', '', data['personal_memo'].strip(), ''])
        if screens:
            out.extend(['## 화면 OCR', ''])
            for shot in screens:
                sec = int(shot['elapsed_ms'] // 1000)
                out.append(f"**{shot['app_name']}** `{sec // 60:02d}:{sec % 60:02d}` · {shot['window_title']}")
                if shot['ocr_text'].strip():
                    out.append(shot['ocr_text'].strip())
                out.append('')
        return '\n'.join(out).rstrip() + '\n'
    if format == 'csv':
        out = io.StringIO(newline=''); writer = csv.writer(out, lineterminator='\r\n')
        writer.writerow(['kind','reference','connection','start','end','speaker','original_speaker_id','speaker_corrected','source','language','target_language','text','translation','status','bookmarked','start_sample','end_sample','effective_speaker_id','speaker_status'])
        def row(kind, **values):
            fields = [kind]+[values.get(k,'') for k in ['reference','connection','start','end','speaker','original_speaker_id','speaker_corrected','source','language','target_language','text','translation','status','bookmarked','start_sample','end_sample','effective_speaker_id','speaker_status']]
            writer.writerow([csv_cell(v) for v in fields])
        row('meeting', reference=m['id'], text=m['title'], status=m['status'])
        for key in ['started_at','ended_at','languages','folder','tags','favorite','notes_revision','metadata_revision']:
            row('meeting_metadata', reference=key, text=json.dumps(m[key],ensure_ascii=False))
        row('export_options', text=json.dumps(data['options'],ensure_ascii=False))
        if notes is not None:
            row('notes', text=notes['text'])
            for reference, quote in notes['sources'].items(): row('evidence', reference=reference, text=quote)
        for c in caps:
            row('translation' if c.get('_whole_translation') else 'caption', reference=c['id'], connection=c['connection'], start=timestamp(c['start_sample']), end=timestamp(c['end_sample']), speaker=c['speaker_label'], original_speaker_id=c['speaker_id'], speaker_corrected=c['speaker_corrected'], source=c['source'], language=c['language'], target_language=c['target_language'], text=c['text'], translation=c['translation'], status=c['status'], bookmarked=c['bookmarked'], start_sample=c['start_sample'], end_sample=c['end_sample'], effective_speaker_id=c['effective_speaker_id'], speaker_status=c['speaker_status'])
        if data['personal_memo'] is not None: row('personal_memo', text=data['personal_memo'])
        for s in screens: row('screen_ocr', reference=s['id'], start=f"{s['elapsed_ms']/1000:.3f}", source=s['app_name'], text=s['ocr_text'])
        for notice in data['notices']: row('notice', text=notice)
        return '\ufeff'+out.getvalue()
    md = format == 'markdown'
    lines = [('# ' if md else '')+m['title'], '', f"UTC: {datetime.fromtimestamp(m['started_at'],timezone.utc).isoformat()}",
             f"상태: {m['status']} · 언어: {' ↔ '.join(m['languages'])}",
             '화자 번호는 회의 안의 목소리 추정이며, 별칭·수정은 사용자 입력입니다.',
             '연결 번호가 달라지면 각 연결의 00:00부터 시간을 표시합니다.', '']
    def heading(title): lines.extend([('## ' if md else '')+title,''])
    def block(text): lines.extend([plain_block(text) if md else text,''])
    if notes is not None:
        heading('회의록')
        # Keep the user's Markdown notes as text, without interpreting embedded HTML here.
        if md: lines.extend([notes['text'],''])
        else: block(notes['text'])
        if notes['sources']:
            heading('회의록 인용 근거')
            for ref, quote in notes['sources'].items(): lines.append(f'[{ref}]');block(quote)
    if caps:
        heading('원문·번역 전사')
        for c in caps:
            lines.append(f"[{c['id']}] 연결 {c['connection']} · {timestamp(c['start_sample'])}–{timestamp(c['end_sample'])} · {c['speaker_label']} · {c['source']} · {c['language']} → {c['target_language']}"+(' · 중요' if c['bookmarked'] else '')+(' · 화자 수정됨' if c['speaker_corrected'] else ''))
            block(c['text']);block(c['translation'] or '')
            if c['status']!='ok':lines.extend([f"처리 상태: {c['status']}",''])
    if data['personal_memo'] is not None:heading('개인 메모');block(data['personal_memo'])
    if screens:
        heading('화면 OCR · 이미지 제외')
        for shot in screens:
            lines.append(f"[{shot['id']}] {shot['elapsed_ms']/1000:.3f}초 · {shot['app_name']} · {shot['window_title']}");block(shot['ocr_text'])
    if data['notices']:
        heading('기록 알림')
        for notice in data['notices']:block(notice)
    return '\n'.join(lines).rstrip()+'\n'


class ExportManagement:
    def export_meeting(self, meeting_id, format, options):
        if not isinstance(format,str) or format not in FORMATS:raise LibraryError('내보내기 형식을 확인해 주세요.')
        if not isinstance(options,dict) or set(options)!=OPTIONS or any(type(v) is not bool for v in options.values()) or not any(options.values()):
            raise LibraryError('내보낼 내용을 하나 이상 선택해 주세요.')
        if format in ('srt', 'vtt') and not options['transcript']:
            raise LibraryError('자막 파일(.srt/.vtt)을 내보내려면 자막 포함을 선택해 주세요.')
        detail=self.get(meeting_id)
        if detail['status']=='recording':raise LibraryError('회의를 종료한 뒤 내보내 주세요.')
        if detail['trashed_at'] is not None:raise LibraryError('휴지통에서 복원한 뒤 내보내 주세요.')
        data={'schema':'yeoul.meeting-export','version':1,'exported_at':time.time(),
              'meeting':{k:detail[k] for k in ['id','title','started_at','ended_at','status','languages','folder','tags','favorite','notes_revision','metadata_revision']},
              'options':dict(options),'notes':None,'captions':[],'personal_memo':None,'screens':[], 'notices':detail['notices']}
        if options['notes'] and detail['notes'] is not None:
            sources={ref:text for ref,text in detail['note_sources'].items() if (ref.startswith('C') and options['transcript']) or (ref.startswith('N') and options['memo']) or (ref.startswith('S') and options['screens'])}
            data['notes']={'text':detail['notes'],'revision':detail['notes_revision'],'sources':sources}
        if options['transcript']:
            connections={f"C{r['row_id']:06d}":r['ordinal']+1 for r in self.db.execute('SELECT c.row_id,s.ordinal FROM captions c JOIN sessions s ON c.session_id=s.id WHERE c.meeting_id=?',(meeting_id,))}
            for c in detail['captions']:
                number=c['effective_speaker_id'];label=f'화자 {number}' if number else '화자 미확인'
                if c['speaker_name']:label+=f" · {c['speaker_name']}"
                item={**c,'connection':connections[c['id']],'speaker_label':label}
                for part in item.get('parts',[]):
                    n=part['effective_speaker_id'];part['speaker_label']=(f'화자 {n}' if n else '화자 미확인')+(f" · {part['speaker_name']}" if part['speaker_name'] else '')
                data['captions'].append(item)
        if options['memo']:data['personal_memo']=detail['annotations']['raw_notes']
        if options['screens']:
            # get() deliberately truncates previews; export reads the complete OCR.
            data['screens']=[self._snapshot_metadata(r)|{'ocr_text':r['ocr_text']} for r in self.db.execute('SELECT * FROM snapshots WHERE meeting_id=? ORDER BY captured_at,row_id',(meeting_id,))]
        content=render_export(data,format);size=len(content.encode('utf-8'))
        if size>MAX_EXPORT_BYTES:raise LibraryError('파일이 16MiB를 넘습니다. 포함할 내용을 줄여 주세요.')
        extension,mime=FORMATS[format]
        title=re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]','_',detail['title']).strip(' .')[:80] or 'meeting'
        title=title.encode('utf-8')[:200].decode('utf-8','ignore').rstrip(' .') or 'meeting'
        day=datetime.fromtimestamp(detail['started_at'],timezone.utc).strftime('%Y-%m-%d')
        suffix=hashlib.sha256(meeting_id.encode()).hexdigest()[:8]
        return {'filename':f'{day}-{title}-{suffix}.{extension}','extension':extension,'mime':mime+'; charset=utf-8','content':content,'bytes':size,
                'counts':{'captions':len(data['captions']),'screens':len(data['screens']),'notes':data['notes'] is not None,'memo':data['personal_memo'] is not None},
                'revisions':{'notes':detail['notes_revision'],'metadata':detail['metadata_revision'],'annotations':detail['annotations']['revision']}}
