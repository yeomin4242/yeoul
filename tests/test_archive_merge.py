import copy,json,sqlite3,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from server.storage.archive import LibraryError
from server.storage.meetings import MeetingLibrary
from tests.test_backups import populate,table_data,assert_context_rotation

class MergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();p=Path(self.tmp.name)
        self.source=MeetingLibrary(p/'source/library.sqlite3');self.target=MeetingLibrary(p/'target/library.sqlite3')
        populate(self.source,'a');populate(self.target,'old')
    def tearDown(self):self.source.close();self.target.close();self.tmp.cleanup()
    def backup(self):return self.source.backup_create()
    def merge(self,selection):
        b=self.backup();version=self.target.backup_version();review=self.target.merge_preview(b['path'],b['manifest'],selection,version)
        return self.target.merge_commit(b['path'],b['manifest'],review['selection'],version)
    def add(self,store,mid):
        store.begin(mid,'s-'+mid,['ko','en']);store.finish(mid,True)

    def test_import_disables_target_retention_without_importing_source_policy(self):
        for store in [self.source,self.target]:
            review=store.retention_preview(30)
            store.retention_configure(30,review['policy']['revision'],review['version'],True)
        self.merge([{'id':'a','action':'import'}])
        self.assertIsNone(self.target.retention_policy()['days'])
        self.assertEqual(self.source.retention_policy()['days'],30)
        self.assertTrue(self.target.get('a')['captions'])

    def test_selective_import_preserves_current_records_globals_original_images_and_all_references(self):
        before=table_data(self.target.db);original=self.source.get('a');key=original['captions'][0]['key']
        self.source.update_annotations('a',2,{'type':'bookmark','caption_key':key,'enabled':True})
        self.source.update_annotations('a',3,{'type':'assign_caption','caption_key':key,'speaker_id':7})
        result=self.merge([{'id':'a','action':'import'}]);detail=self.target.get('a')
        self.assertTrue(result['merged']);self.assertIsNone(self.target.db.execute('PRAGMA foreign_key_check').fetchone())
        self.assertNotEqual(detail['captions'][0]['id'],original['captions'][0]['id']);self.assertNotEqual(detail['captions'][0]['key'],key)
        self.assertEqual(detail['captions'][0]['text'],original['captions'][0]['text']);self.assertEqual(detail['captions'][0]['effective_speaker_id'],7);self.assertTrue(detail['captions'][0]['bookmarked'])
        self.assertIn('['+detail['captions'][0]['id']+']',detail['notes']);self.assertEqual(detail['annotations']['raw_notes'],'private memo')
        image=self.target.get_snapshot('a',detail['snapshots'][0]['id']);self.assertEqual(image['jpeg_base64'],self.source.get_snapshot('a',original['snapshots'][0]['id'])['jpeg_base64'])
        self.assertNotEqual(detail['snapshots'][0]['capture_id'],original['snapshots'][0]['capture_id'])
        after=table_data(self.target.db)
        for table in ['meeting_vocabulary','note_templates','saved_questions','meeting_preparations','preparation_meetings']:self.assertEqual(after[table],before[table])
        for row in before['meetings']:self.assertIn(row,after['meetings'])
        self.assertEqual(self.target.get('old')['notes'],'다음 버전 [C000001]')
        history=self.target.notes_history('a');self.assertEqual(len(history),2)
        for entry in history:
            version=self.target.notes_version('a',entry['id']);self.assertIn(detail['captions'][0]['id'],version['notes']);self.assertTrue(all(not k.startswith('C') or k==detail['captions'][0]['id'] for k in version['note_sources']))

    def test_legacy_caption_ids_become_working_bookmarks_and_speaker_corrections(self):
        original=self.source.get('a')['captions'][0]
        with self.source.db:
            row=self.source.db.execute("SELECT data FROM meeting_annotations WHERE meeting_id='a'").fetchone();state=json.loads(row[0]);state['overrides']={original['id']:2};state['bookmarks']=[original['id'],original['key']]
            self.source.db.execute("UPDATE meeting_annotations SET data=? WHERE meeting_id='a'",(json.dumps(state),))
        self.merge([{'id':'a','action':'import'}]);detail=self.target.get('a');caption=detail['captions'][0]
        self.assertTrue(caption['bookmarked']);self.assertTrue(caption['speaker_corrected']);self.assertEqual(caption['speaker_name'],'연구자')
        self.assertEqual(detail['annotations']['bookmarks'],[caption['key']]);self.assertEqual(detail['annotations']['overrides'],{caption['key']:2})

    def test_copy_keeps_an_existing_same_id_and_separate_speaker_namespaces(self):
        with self.source.db:self.source.db.execute("UPDATE captions SET speaker_id=2 WHERE meeting_id='a'")
        self.add(self.target,'a');before=table_data(self.target.db);out=self.merge([{'id':'a','action':'copy'}]);mid=out['meeting_ids'][0]
        self.assertNotEqual(mid,'a');self.assertEqual(self.target.get(mid)['title'],'검증 a 사본')
        self.assertEqual(self.target.get('a')['title'],next(r[1] for r in before['meetings'] if r[0]=='a'))
        self.assertEqual(self.target.get(mid)['captions'][0]['speaker_id'],2)
        self.assertNotEqual(self.target.get(mid)['captions'][0]['key'],self.source.get('a')['captions'][0]['key'])

    def test_duplicates_require_a_choice_and_a_changed_archive_invalidates_review(self):
        self.add(self.target,'a');b=self.backup();v=self.target.backup_version()
        with self.assertRaises(LibraryError):self.target.merge_preview(b['path'],b['manifest'],[{'id':'a','action':'import'}],v)
        plan=self.target.merge_preview(b['path'],b['manifest'],[{'id':'a','action':'replace'}],v)
        self.target.update_metadata('old',1,{'title':'changed'})
        with self.assertRaises(LibraryError):self.target.merge_commit(b['path'],b['manifest'],plan['selection'],v)
        self.assertEqual(self.target.get('a')['captions'],[]);self.assertEqual(self.target.backup_recoveries(),[])

    def test_replacement_invalidates_dependent_facts_and_stale_edits_but_preserves_other_records(self):
        self.add(self.target,'a');self.target.save_question('old-a',['a'],'question','ko',{'found':False,'items':[]})
        preparation=self.target.save_preparation(None,None,{'title':'Keep this agenda','agenda':'original agenda','language':'ko','scheduled_at':None,'related_meeting_ids':['a']})
        old=self.target.get('a');other=self.target.get('old');out=self.merge([{'id':'a','action':'replace'}]);new=self.target.get('a')
        self.assertEqual(new['captions'][0]['text'],self.source.get('a')['captions'][0]['text']);self.assertGreater(new['metadata_revision'],old['metadata_revision']);self.assertGreater(new['notes_revision'],old['notes_revision'])
        with self.assertRaises(LibraryError):self.target.update_metadata('a',old['metadata_revision'],{'title':'stale'})
        with self.assertRaises(LibraryError):self.target.update_annotations('a',old['annotations']['revision'],{'type':'save_raw_notes','text':'stale'})
        self.assertIsNone(self.target.db.execute("SELECT id FROM meeting_questions WHERE id='old-a'").fetchone());self.assertEqual(out['summary']['affected_current_questions'],1)
        p=self.target.db.execute('SELECT * FROM meeting_preparations WHERE id=?',(preparation['id'],)).fetchone();self.assertEqual(p['agenda'],'original agenda');self.assertGreater(p['revision'],preparation['revision']);self.assertIsNone(p['brief'])
        self.assertEqual(self.target.get('old'),other)
        self.assertEqual(self.target.notes_history('a')[0]['revision'],new['notes_revision'])

    def test_questions_import_only_with_their_complete_scope_and_remap_exact_evidence(self):
        self.add(self.source,'other');detail=self.source.get('a');cap=detail['captions'][0]
        self.source.save_question('multi',['a','other'],'question','ko',{'found':True,'items':[{'text':'Keep literal C000001 in this answer','sources':[{'id':'E000001','meeting_id':'a','meeting_title':'검증 a','kind':'transcript','reference':cap['id'],'quote':cap['text']}]}]})
        b=self.backup();v=self.target.backup_version();review=self.target.merge_preview(b['path'],b['manifest'],[{'id':'a','action':'copy'}],v);self.assertEqual(review['summary']['excluded_questions'],1)
        out=self.target.merge_commit(b['path'],b['manifest'],[{'id':'a','action':'copy'},{'id':'other','action':'copy'}],v)
        ids=out['meeting_ids'];question=next(q for q in self.target.question_history(ids)['items'] if q['question']=='question');source=question['items'][0]['sources'][0]
        self.assertEqual(question['items'][0]['text'],'Keep literal C000001 in this answer');self.assertEqual(source['quote'],cap['text']);self.assertIn(source['meeting_id'],ids)
        actual=self.target.get(source['meeting_id']);self.assertEqual(source['reference'],actual['captions'][0]['id'])

    def test_pending_jobs_are_cancelled_and_prepared_agenda_is_an_independent_snapshot(self):
        p=self.source.save_preparation(None,None,{'title':'Historic agenda','agenda':'Agenda is not speech','language':'ko','scheduled_at':None,'related_meeting_ids':[]})
        self.source.begin('prepared','s-prepared',['ko','en'],{'id':p['id'],'revision':p['revision']});self.source.finish('prepared',True)
        with self.source.db:self.source.db.execute("INSERT INTO auto_notes_jobs VALUES('prepared','queued','ko',0,'',0,0)")
        old_preps=table_data(self.target.db)['meeting_preparations'];out=self.merge([{'id':'prepared','action':'import'}])
        self.assertEqual(out['paused_jobs'],1);self.assertEqual(self.target.auto_notes_status('prepared')['state'],'cancelled')
        self.assertEqual(self.target.meeting_preparation('prepared')['agenda'],'Agenda is not speech');self.assertIsNone(self.target.db.execute("SELECT preparation_id FROM meeting_preparation_uses WHERE meeting_id='prepared'").fetchone()[0])
        self.assertEqual(table_data(self.target.db)['meeting_preparations'],old_preps)

    def test_malformed_json_cross_meeting_relations_and_disk_transaction_failure_roll_back(self):
        with self.source.db:self.source.db.execute("UPDATE note_sources SET data='[]' WHERE meeting_id='a'")
        before=table_data(self.target.db)
        with self.assertRaises(LibraryError):self.merge([{'id':'a','action':'import'}])
        self.assertEqual(table_data(self.target.db),before)
        with self.source.db:
            self.source.db.execute("UPDATE note_sources SET data='{}' WHERE meeting_id='a'")
            self.source.db.execute("UPDATE captions SET session_id='s-trash-a' WHERE meeting_id='a'")
        self.assertIsNone(self.source.db.execute('PRAGMA foreign_key_check').fetchone())
        with self.assertRaises(LibraryError):self.merge([{'id':'a','action':'import'},{'id':'trash-a','action':'import'}])
        self.assertEqual(table_data(self.target.db),before)

    def test_rollback_on_duplicate_generated_ids_and_full_recovery_restore(self):
        b=self.backup();v=self.target.backup_version();before=table_data(self.target.db)
        with patch('server.storage.archive_merge.uuid.uuid4',return_value=SimpleNamespace(hex='f'*32)):
            with self.assertRaises(LibraryError):self.target.merge_commit(b['path'],b['manifest'],[{'id':'a','action':'import'},{'id':'trash-a','action':'import'}],v)
        self.assertEqual(table_data(self.target.db),before)
        out=self.merge([{'id':'a','action':'import'}]);recovery=self.target.backup_recovery(out['recovery_id']);preview=self.target.backup_inspect(recovery['path'],recovery['manifest']);self.target.backup_restore(recovery['path'],recovery['manifest'],preview['target_version'])
        after=table_data(self.target.db);before['meeting_vocabulary'][0]=(1,before['meeting_vocabulary'][0][1]+1,before['meeting_vocabulary'][0][2]);assert_context_rotation(self,after,before)

    def test_oversized_or_malformed_question_json_is_rejected_before_recovery_or_mutation(self):
        before=table_data(self.target.db)
        for value in ['not json',json.dumps({'padding':'x'*(16*1024*1024)})]:
            with self.source.db:self.source.db.execute('UPDATE meeting_questions SET result=?',(value,))
            with self.assertRaises(LibraryError):self.merge([{'id':'a','action':'import'}])
            self.assertEqual(table_data(self.target.db),before);self.assertEqual(self.target.backup_recoveries(),[])

    def test_invalid_image_metadata_or_jpeg_rolls_back_without_reencoding_valid_originals(self):
        before=table_data(self.target.db)
        with self.source.db:self.source.db.execute("UPDATE snapshots SET width=width+1 WHERE meeting_id='a'")
        with self.assertRaises(LibraryError):self.merge([{'id':'a','action':'import'}])
        self.assertEqual(table_data(self.target.db),before)
        with self.source.db:self.source.db.execute("UPDATE snapshots SET jpeg=x'FFD8FFD9' WHERE meeting_id='a'")
        with self.assertRaises(LibraryError):self.merge([{'id':'a','action':'import'}])
        self.assertEqual(table_data(self.target.db),before)

    def test_catalog_search_folder_trash_and_pagination_are_exact(self):
        for i in range(60):
            self.add(self.source,'more-'+str(i));self.source.update_metadata('more-'+str(i),0,{'title':'러시아어 Проверка '+str(i),'folder':'연구' if i<55 else 'Other'})
        b=self.backup();first=self.target.merge_catalog(b['path'],b['manifest'],{'folder':'연구','query':'ПРОВЕРКА'})
        all_rows=self.target.merge_catalog(b['path'],b['manifest'],{'folder':'연구'},page_size=1000);self.assertEqual(len(all_rows['items']),55);self.assertIsNone(all_rows['next_offset'])
        self.assertEqual(first['total'],55);self.assertEqual(len(first['items']),50);last=self.target.merge_catalog(b['path'],b['manifest'],{'folder':'연구'},first['next_offset']);self.assertEqual(len(last['items']),5)
        self.assertFalse({r['id'] for r in first['items']}&{r['id'] for r in last['items']})
        trash=self.target.merge_catalog(b['path'],b['manifest'],{'trash':'only'});self.assertEqual([r['id'] for r in trash['items']],['trash-a'])
        for selection in [[],[{'id':'a','action':'import'}]*2,[{'id':'a','action':'skip'}],[{'id':'x'+str(i),'action':'import'} for i in range(1001)]]:
            with self.assertRaises(LibraryError):self.target.merge_preview(b['path'],b['manifest'],selection,self.target.backup_version())
