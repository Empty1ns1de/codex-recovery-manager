import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from crm import core

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name); self.root = self.base / 'home'; self.root.mkdir()
        self.rollout = self.root / 'sessions/2026/12/14/rollout-demo.jsonl'; self.rollout.parent.mkdir(parents=True)
        records = [
          {'timestamp':'2026-12-14T01:00:00Z','type':'session_meta','payload':{'id':'demo','cwd':'project'}},
          {'type':'response_item','payload':{'type':'message','role':'user','content':[{'type':'input_text','text':'Привет Fate'}]}},
          {'type':'event_msg','payload':{'type':'user_message','message':'Привет Fate'}},
          {'type':'response_item','payload':{'type':'message','role':'assistant','content':[{'type':'output_text','text':'Armored Core'}]}},
          {'type':'response_item','payload':{'type':'message','role':'developer','content':[{'text':'do not export'}]}}]
        self.rollout.write_text('\n'.join(json.dumps(r,ensure_ascii=False) for r in records)+'\n{broken\n',encoding='utf-8')
    def test_parse_and_search(self):
        s=core.parse_session(self.rollout); self.assertEqual(len(s.messages),2); self.assertEqual(s.errors,1)
        self.assertEqual(len(core.scan(self.root,'armored core')),1); self.assertEqual(core.scan(self.root,'missing'),[])
        self.assertEqual(len(core.scan(self.root,'FATE')),1)
    def test_empty(self):
        self.rollout.write_bytes(b''); self.assertIn('0 bytes',core.parse_session(self.rollout).status)
    def test_index(self):
        (self.root/'session_index.jsonl').write_text('{"id":"demo","thread_name":"Custom name"}\n')
        self.assertEqual(core.scan(self.root)[0].title,'Custom name')
    def test_event_fallback(self):
        self.rollout.write_text('{"type":"event_msg","payload":{"type":"agent_message","message":"hello"}}\n')
        self.assertEqual(core.parse_session(self.rollout).messages[0].text,'hello')
    def test_export(self):
        s=core.parse_session(self.rollout); dest=self.base/'session.json'; core.export_session(s,dest,'json')
        self.assertEqual(json.loads(dest.read_text())['messages'][1]['text'],'Armored Core')
        with self.assertRaises(FileExistsError): core.export_session(s,dest,'json')
    def test_backup_wal_and_restore(self):
        (self.root/'auth.json').write_text('private')
        with sqlite3.connect(self.root/'state_5.sqlite') as db:
            db.execute('PRAGMA journal_mode=WAL'); db.execute('CREATE TABLE threads (id TEXT)'); db.execute("INSERT INTO threads VALUES ('demo')"); db.commit()
            backup=core.snapshot(self.root,self.base/'backups')
            self.assertEqual(len(core.verify(backup)),2); self.assertFalse((backup/'auth.json').exists())
            dest=core.restore(backup,self.base/'restored')
            with closing(sqlite3.connect(dest/'state_5.sqlite')) as copy:
                self.assertEqual(copy.execute('SELECT id FROM threads').fetchone(),('demo',))
            self.assertEqual((dest/self.rollout.relative_to(self.root)).read_bytes(),self.rollout.read_bytes())
            with self.assertRaises(FileExistsError): core.restore(backup,dest)
        db.close()
    def test_tampering(self):
        backup=core.snapshot(self.root,self.base/'backups'); (backup/self.rollout.relative_to(self.root)).write_text('bad')
        with self.assertRaises(ValueError): core.verify(backup)
    def test_traversal(self):
        backup=core.snapshot(self.root,self.base/'backups'); m=backup/core.MANIFEST; data=json.loads(m.read_text()); data['files'][0]['path']='../escape'; m.write_text(json.dumps(data))
        with self.assertRaises(ValueError): core.verify(backup)
    def test_no_nested_backup(self):
        with self.assertRaises(ValueError): core.snapshot(self.root,self.root/'backup')
    def test_symlink_skipped(self):
        try: (self.rollout.parent/'rollout-link.jsonl').symlink_to(self.rollout)
        except OSError: self.skipTest('Symlinks not available')
        self.assertEqual(len(list(core.session_files(self.root))),1)
    def test_compressed(self):
        try: import zstandard
        except ImportError: self.skipTest('zstandard not installed')
        compressed=self.rollout.with_suffix('.jsonl.zst'); compressed.write_bytes(zstandard.ZstdCompressor().compress(self.rollout.read_bytes()))
        self.assertEqual(len(core.parse_session(compressed).messages),2)

    def test_injected_context_and_mixed_records(self):
        rows = [
          {'type':'response_item','payload':{'type':'message','role':'user','content':'<environment_context><cwd>test</cwd></environment_context>'}},
          {'type':'event_msg','payload':{'type':'user_message','message':'Real question'}},
          {'type':'response_item','payload':{'type':'message','role':'user','content':'Real question'}},
          {'type':'event_msg','payload':{'type':'agent_message','message':'Real answer'}}]
        self.rollout.write_text('\n'.join(map(json.dumps,rows)))
        parsed = core.parse_session(self.rollout)
        self.assertEqual(parsed.title,'Real question')
        self.assertCountEqual([m.text for m in parsed.messages],['Real question','Real answer'])
        self.assertEqual(core.scan(self.root)[0].title,'Real question')
        self.assertEqual(core.scan(self.root,'environment_context'),[])
    def test_sqlite_titles_and_missing_rollout(self):
        with closing(sqlite3.connect(self.root/'state_5.sqlite')) as db:
            db.execute('CREATE TABLE threads (id TEXT,title TEXT,cwd TEXT,created_at INTEGER)')
            db.executemany('INSERT INTO threads VALUES (?,?,?,?)',[('demo','Database title','project',1700000000),('absent','Lost thread','other',1700000000)])
            db.commit()
        rows = {r.id:r for r in core.scan(self.root)}
        self.assertEqual(rows['demo'].title,'Database title')
        self.assertTrue(rows['absent'].metadata_only)
        self.assertEqual(rows['absent'].status,'Missing rollout file')
    def test_metadata_only(self):
        self.rollout.write_text('{"type":"session_meta","payload":{"id":"demo"}}\n')
        s=core.parse_session(self.rollout)
        self.assertEqual(s.status,'Metadata only'); self.assertEqual(s.records,1)
    def test_oversized_record(self):
        from unittest.mock import patch
        self.rollout.write_text('x'*5000+'\n'+json.dumps({'type':'event_msg','payload':{'type':'user_message','message':'after'}})+'\n')
        with patch.object(core,'MAX_RECORD',1024):
            s=core.parse_session(self.rollout)
        self.assertEqual(s.skipped,1); self.assertEqual(s.messages[0].text,'after'); self.assertEqual(s.status,'Partial preview')
    def test_progress(self):
        updates=[]
        backup=core.snapshot(self.root,self.base/'backups',lambda *a:updates.append(a))
        self.assertEqual(len(core.verify(backup)),1)
        self.assertTrue(any(x[0]=='copy' and x[1]==x[2] for x in updates))
        self.assertTrue(any(x[0]=='verify' and x[1]==x[2] for x in updates))

    def test_internal_review(self):
        prompt='The following is the Codex agent history whose request action you are assessing. PRIVATE'
        self.rollout.write_text('\n'.join(map(json.dumps,[
            {'type':'session_meta','payload':{'id':'demo'}},
            {'type':'event_msg','payload':{'type':'user_message','message':prompt}},
            {'type':'event_msg','payload':{'type':'agent_message','message':'review response'}}])))
        (self.root/'session_index.jsonl').write_text(json.dumps({'id':'demo','thread_name':prompt}))
        s=core.parse_session(self.rollout)
        self.assertTrue(s.service); self.assertEqual(s.status,'Internal review')
        self.assertEqual(s.title,'Internal Codex review')
        self.assertNotIn(prompt,[m.text for m in s.messages])
        self.assertTrue(core.scan(self.root)[0].service)
        self.assertEqual(core.scan(self.root,'PRIVATE'),[])

    def test_checkpoint_history(self):
        def msg(role, text): return {'type':'message','role':role,'content':[{'text':text}]}
        records=[{'type':'session_meta','payload':{'id':'demo'}},
            {'type':'compacted','timestamp':'2026-12-14T01:00:00Z','payload':{'replacement_history':[msg('user','Old checkpoint')]}},
            {'type':'compacted','timestamp':'2026-12-14T02:00:00Z','payload':{'replacement_history':[msg('user','<environment_context>secret</environment_context>'),msg('user','Recoverable question'),msg('assistant','Retained answer'),{'type':'compaction','encrypted_content':'opaque'}]}}]
        self.rollout.write_text('\n'.join(map(json.dumps,records)))
        parsed=core.parse_session(self.rollout)
        self.assertEqual(parsed.status,'Compacted history'); self.assertEqual(parsed.title,'Recoverable question')
        self.assertEqual(parsed.messages,[]); self.assertEqual([m.text for m in parsed.checkpoint_messages],['Recoverable question','Retained answer'])
        self.assertEqual(parsed.opaque_compactions,1)
        rows=core.scan(self.root,'retained answer'); self.assertEqual(len(rows),1); self.assertEqual(rows[0].status,'Compacted history'); self.assertEqual(rows[0].checkpoint_messages,[])
        path=self.base/'checkpoint.md'; core.export_session(parsed,path,'md'); self.assertIn('not original transcript',path.read_text())

    def test_opaque_compaction(self):
        self.rollout.write_text(json.dumps({'type':'response_item','payload':{'type':'compaction','encrypted_content':'opaque'}}))
        parsed=core.parse_session(self.rollout)
        self.assertEqual(parsed.status,'Compaction without readable text')
        self.assertEqual(parsed.opaque_compactions,1)
        self.assertEqual(parsed.messages,[])

    def test_plain_compaction_summary(self):
        self.rollout.write_text(json.dumps({'type':'compacted','payload':{'message':'Retained summary'}}))
        s=core.parse_session(self.rollout)
        self.assertEqual(s.checkpoint_messages[0].role,'summary')
        self.assertEqual(s.status,'Compacted history')

    def test_preview_keeps_partial_flag(self):
        from unittest.mock import patch
        self.rollout.write_text('x'*5000+'\n'+json.dumps({'type':'event_msg','payload':{'type':'user_message','message':'after'}})+'\n')
        with patch.object(core,'MAX_RECORD',1024):
            self.assertEqual(core.parse_session(self.rollout,preview=True).status,'Partial preview')

if __name__=='__main__': unittest.main()
