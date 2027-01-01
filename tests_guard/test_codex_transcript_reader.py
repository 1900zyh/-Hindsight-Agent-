"""Real temporary files with self-contained synthetic native rollout shapes."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tests_guard.codex_rollout_fixture import SESSION, synthetic_codex_rollout

ROOT=Path(__file__).resolve().parents[1]
def load(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/('memory_guard/'+name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module
reader_module=load('codex_transcript_reader')
Reader=reader_module.CodexTranscriptReader
Error=reader_module.TranscriptReadError
fold=load('codex_recovery').fold_codex_original


class CodexTranscriptReaderTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='guard-rollout-reader-')
        self.addCleanup(self.temporary.cleanup)
        self.base=Path(self.temporary.name).resolve()
        self.home=self.base/'sessions';self.home.mkdir()
        self.cwd=self.base/'work';self.cwd.mkdir()
        self.folder=self.home/'2027';self.folder.mkdir()
        self.path=self.folder/'rollout.jsonl'
        self.fixture=synthetic_codex_rollout(str(self.cwd))
        self.session=SESSION
        self.rows=deepcopy(self.fixture['transcripts'][0]['rows'])
        self.write(self.rows)
        self.reader=Reader(self.home,self.cwd)
        self.addCleanup(self.reader.close)

    def write(self,rows):
        self.path.write_bytes(b''.join(json.dumps(row,ensure_ascii=False).encode('utf8')+b'\n' for row in rows))

    def binding(self):return self.reader.register(self.session,self.path)

    def test_synthetic_file_snapshot_passes_pure_fold(self):
        binding=self.binding();rows=self.reader.read(binding)
        self.assertEqual(rows,self.rows)
        prompt=next(row for row in self.fixture['hookEvents'] if row.get('prompt','').startswith('fixture-correction'))
        value=fold(rows,session_id=self.session,cwd=str(self.cwd),turn_id=prompt['turn_id'],
                   prompt_digest=sha256(prompt['prompt'].encode('utf8')).hexdigest(),owner_primary=True)
        self.assertEqual(value['state'],'consumed',value)

    def test_synthetic_complete_rollout_copy_reads_without_rewriting(self):
        path=self.folder/'complete-copy.jsonl'
        complete=self.path.read_bytes()
        path.write_bytes(complete)
        reader=Reader(path.parent,self.cwd)
        self.addCleanup(reader.close)
        self.assertEqual(reader.read(reader.register(self.session,path)),self.rows)
        self.assertEqual(path.read_bytes(),complete)

    def test_opaque_binding_rejects_paths_and_fabricated_tokens(self):
        token=self.binding()
        self.assertRegex(token,'^[0-9a-f]{64}$')
        for value in (str(self.path),'0'*64,{},None):
            with self.subTest(value=value),self.assertRaises(Error):self.reader.read(value)

    def test_duplicate_session_and_same_file_registration_rejected(self):
        self.binding()
        with self.assertRaises(Error):self.reader.register(self.session,self.path)
        with self.assertRaises(Error):self.reader.register('00000000-0000-0000-0000-000000000001',self.path)

    def test_append_new_complete_record_preserves_prefix(self):
        token=self.binding()
        extra={'ordinal':len(self.rows),'type':'world_state','payload':{}}
        with self.path.open('ab') as stream:stream.write(json.dumps(extra).encode()+b'\n')
        self.assertEqual(self.reader.read(token),self.rows+[extra])

    def test_shrink_invalidates_even_after_restoration(self):
        token=self.binding();self.write(self.rows[:-1])
        with self.assertRaises(Error):self.reader.read(token)
        self.write(self.rows)
        with self.assertRaisesRegex(Error,'binding_invalidated'):self.reader.read(token)

    def test_same_inode_same_size_prefix_change_is_rejected(self):
        token=self.binding();raw=self.path.read_bytes()
        self.path.write_bytes(raw.replace(b'fixture-answer-0',b'fixture-answer-X'))
        with self.assertRaisesRegex(Error,'prefix_changed'):self.reader.read(token)

    def test_file_replacement_rejected(self):
        token=self.binding();replacement=self.folder/'new.jsonl';replacement.write_bytes(self.path.read_bytes())
        replacement.replace(self.path)
        with self.assertRaisesRegex(Error,'file_replaced'):self.reader.read(token)

    def test_parent_directory_replacement_rejected(self):
        token=self.binding();old=self.home/'old';self.folder.rename(old);self.folder.mkdir()
        self.path.write_bytes((old/'rollout.jsonl').read_bytes())
        with self.assertRaisesRegex(Error,'directory_replaced'):self.reader.read(token)

    def test_startup_root_replacement_rejected(self):
        token=self.binding();self.home.rename(self.base/'old-root');self.home.mkdir()
        with self.assertRaisesRegex(Error,'directory_replaced'):self.reader.read(token)

    def test_escape_and_dotdot_are_rejected(self):
        outside=self.base/'outside.jsonl';outside.write_bytes(self.path.read_bytes())
        for path in (outside,self.home/'..'/'outside.jsonl',Path('relative.jsonl')):
            with self.subTest(path=path),self.assertRaises(Error):self.reader.register(self.session,path)

    def test_symlink_parent_or_leaf_rejected(self):
        for is_directory in (False,True):
            link=self.home/('dir-link' if is_directory else 'file-link')
            try:link.symlink_to(self.folder if is_directory else self.path,target_is_directory=is_directory)
            except OSError as error:
                if os.name=='nt' and getattr(error,'winerror',None)==1314:continue
                raise
            with self.assertRaisesRegex(Error,'symlink_or_reparse_path'):
                self.reader.register(self.session,link/'rollout.jsonl' if is_directory else link)

    @unittest.skipUnless(os.name=='nt','Windows extended-path spelling')
    def test_windows_extended_path_spelling_pins_same_physical_file(self):
        prefix=chr(92)*2+'?'+chr(92)
        reader=Reader(prefix+str(self.home),prefix+str(self.cwd));self.addCleanup(reader.close)
        token=reader.register(self.session,prefix+str(self.path))
        self.assertEqual(reader.read(token),self.rows)

    def test_truncated_tail_no_newline_blank_and_invalid_utf8_rejected(self):
        raw=self.path.read_bytes()
        for data in (raw[:-1],raw+b'{',raw+b'\n',b'\xff\n',b'\xef\xbb\xbf'+raw):
            with self.subTest(data=data[-12:]):
                self.path.write_bytes(data)
                with self.assertRaises(Error):self.binding()

    def test_duplicate_json_member_and_nonfinite_are_rejected(self):
        for data in (b'{"ordinal":0,"ordinal":0}\n',b'{"ordinal":0,"v":NaN}\n',
                     b'{"ordinal":0,"v":1e999}\n'):
            self.path.write_bytes(data)
            with self.assertRaises(Error):self.binding()

    def test_modification_during_open_read_is_rejected(self):
        token=self.binding();stamp=reader_module._stamp;calls=0
        def changing(path):
            nonlocal calls
            if path==self.path:
                calls+=1
                if calls==2:
                    with self.path.open('ab') as stream:stream.write(b'{}\n')
            return stamp(path)
        with patch.object(reader_module,'_stamp',side_effect=changing):
            with self.assertRaisesRegex(Error,'changed_during_read'):self.reader.read(token)

    def test_returned_rows_are_detached_from_reader_state(self):
        token=self.binding();rows=self.reader.read(token);rows[0]['payload']['id']='changed'
        self.assertEqual(self.reader.read(token),self.rows)

    def test_symlink_startup_root_rejected(self):
        link=self.base/'linked-root'
        try:link.symlink_to(self.home,target_is_directory=True)
        except OSError as error:
            if os.name=='nt' and getattr(error,'winerror',None)==1314:
                self.skipTest('Windows account cannot create symbolic links')
            raise
        with self.assertRaisesRegex(Error,'symlink_or_reparse_path'):Reader(link,self.cwd)

    def test_ordinal_gap_bool_and_duplicate_are_rejected(self):
        for ordinal in (0,True,19):
            rows=deepcopy(self.rows);rows[17]['ordinal']=ordinal;self.write(rows)
            with self.assertRaisesRegex(Error,'noncontiguous_ordinals'):self.binding()

    def test_session_and_cwd_mismatch_are_rejected(self):
        for field,value in (('id','other'),('session_id','other'),('cwd',str(self.base))):
            rows=deepcopy(self.rows);rows[0]['payload'][field]=value;self.write(rows)
            with self.assertRaises(Error):self.binding()

    def test_duplicate_meta_and_empty_log_rejected(self):
        rows=deepcopy(self.rows);extra=deepcopy(rows[0]);extra['ordinal']=len(rows);rows.append(extra);self.write(rows)
        with self.assertRaisesRegex(Error,'session_meta_not_first_unique'):self.binding()
        self.path.write_bytes(b'')
        with self.assertRaisesRegex(Error,'incomplete_jsonl_tail'):self.binding()

    def test_size_and_row_limits_are_enforced(self):
        for options in ({'max_bytes':100},{'max_rows':2}):
            reader=Reader(self.home,self.cwd,**options);self.addCleanup(reader.close)
            with self.assertRaises(Error):reader.register(self.session,self.path)
        for options in ({'max_bytes':True},{'max_rows':0}):
            with self.assertRaises(Error):Reader(self.home,self.cwd,**options)

    def test_unregister_and_close_remove_capability(self):
        token=self.binding();self.reader.unregister(token)
        with self.assertRaisesRegex(Error,'unknown_binding'):self.reader.read(token)
        token=self.binding();self.reader.close()
        with self.assertRaises(Error):self.reader.read(token)
        with self.assertRaisesRegex(Error,'reader_closed'):self.binding()


if __name__=='__main__':unittest.main(verbosity=2)
