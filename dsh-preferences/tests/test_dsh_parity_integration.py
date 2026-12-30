"""Synthetic DSH source, owner isolation and independent model bindings."""
import importlib.util
import io
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from dsh_prefs import collector, comparison, facts, hook, learning, llm, manual, prefs, service, settings


class DshOriginTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path=self.root/'source.jsonl.zstd'
        self.path.touch()
        self.at=time.time()-5
        self.owner='a'*64
        self.enterContext(patch.object(prefs,'DB',self.root/'prefs.sqlite3'))
        self.enterContext(patch.object(facts.project,'key',return_value=self.owner))
        self.enterContext(patch.object(facts.collector,'_path',return_value=self.path))
        self.registry=[dict(id='session',cwd='synthetic',rollout_path=str(self.path))]
        self.events=[dict(type='session',id='session',cwd='synthetic',isSeeded=False)]

    def message(self,text,*,kind='user',rpc=True):
        source=dict(kind=kind)
        if rpc:source['rpcId']='composer'
        return dict(type='user/message',time=int(self.at*1000),data=dict(
            id=str(len(self.events)),role='user',source=source,content=[dict(type='text',text=text)]))

    def turn(self,text,*,completed=True,kind='user',rpc=True):
        self.events.extend([dict(type='turn/start',data=dict(turn=1)),self.message(text,kind=kind,rpc=rpc),
            dict(type='turn/end',data=dict(turn=1,reason=dict(kind='completed' if completed else 'aborted')))])

    def resolve(self):
        raw='\n'.join(json.dumps(e) for e in self.events).encode()
        with patch.object(facts.history,'_open_session',side_effect=lambda _:io.BytesIO(raw)):
            return facts.originals(dict(session='session',occurred=self.at,mentioned=self.at),
                                   '以后交付附上复现步骤',registry=self.registry)

    def test_completed_owner_message_is_verified(self):
        self.turn('以后交付附上复现步骤')
        self.assertEqual(self.resolve()[0]['text'],'以后交付附上复现步骤')

    def test_plugin_and_unstamped_messages_are_excluded(self):
        for kind,rpc in [('plugin:hindsight',True),('user',False)]:
            self.events=self.events[:1]
            self.turn('以后交付附上复现步骤',kind=kind,rpc=rpc)
            self.assertEqual(self.resolve(),[])

    def test_aborted_and_private_turns_are_excluded(self):
        self.turn('以后交付附上复现步骤',completed=False)
        self.assertEqual(self.resolve(),[])
        self.events=self.events[:1]
        self.turn('以后交付附上复现步骤，本轮不要记录')
        self.assertEqual(self.resolve(),[])

    def test_fork_and_wrong_session_are_excluded(self):
        self.turn('以后交付附上复现步骤')
        self.events[0]['parentSession']='parent'
        self.assertEqual(self.resolve(),[])
        self.events[0].pop('parentSession')
        self.events[0]['id']='other'
        self.assertEqual(self.resolve(),[])

    def test_future_source_is_excluded(self):
        self.at+=1800
        self.turn('以后交付附上复现步骤')
        self.at-=1800
        self.assertEqual(self.resolve(),[])

    def test_normal_hook_never_queues_raw_message_in_fact_mode(self):
        learning.configure(True)
        facts.activate()
        with patch.object(service,'start',return_value=True),patch.object(prefs,'context',return_value='context'):
            result=hook._handle_facts(dict(event='prompt',prompt='解释排序算法'), 'session','turn',self.owner,time.monotonic())
        self.assertEqual(result,{'context':'context'})
        self.assertEqual(learning.status()['counts'],{})

    def test_first_activation_preserves_existing_preferences_and_sets_baseline(self):
        item=prefs.save('回复时先给结论','通用',local_only=True)
        learning.configure(True)
        facts.activate(since=self.at)
        with prefs._db() as db:
            self.assertEqual(float(db.execute("SELECT value FROM learning_meta WHERE key='first_active_at'").fetchone()[0]),self.at)
        self.assertEqual(prefs.list_items()[0]['id'],item)

    def test_three_verified_dsh_projects_activate_and_invalid_source_removes_vote(self):
        learning.configure(True)
        facts.activate()
        self.enterContext(patch.object(learning,'_seal',lambda t:t.encode()))
        self.enterContext(patch.object(learning,'_unseal',lambda b:bytes(b).decode()))
        self.enterContext(patch.object(llm,'compare',side_effect=lambda p,e:[dict(id=r['id'],match='',relation='distinct') for r in p]))
        self.enterContext(patch.object(facts,'verify',side_effect=lambda rows,jobs:[dict(r,verified=True,event_time=self.at) for r in rows]))
        text='我喜欢每次交付附上复现步骤。'
        stamp=datetime.fromtimestamp(self.at,timezone.utc).isoformat()
        ids=[]
        for index,char in enumerate('abc'):
            owner=char*64
            row=dict(id='fact',text=text,metadata=dict(harness='dsh',source='chat'),tags=['harness:dsh'],
                     document_id='conversation:session',fact_type='world',state='valid',
                     updated_at=stamp,occurred_start=stamp,mentioned_at=stamp)
            with patch.object(facts.project,'key',return_value=owner),patch.object(facts.workspace,'digest_bank',return_value=owner):
                self.assertEqual(facts._ingest('dsh-'+char,'示例',row,{'session':dict(cwd='fixture')},time.time()),1)
            learning.drain_once(extractor=lambda msgs:[dict(source_id=m['id'],topic='reproduction_steps',scope='通用',
                text='交付附上复现步骤。',evidence=m['text'],explicit=False,action='upsert') for m in msgs])
            with prefs._db() as db:
                ids.append(db.execute('SELECT job FROM fact_sources WHERE bank=?',('dsh-'+char,)).fetchone()[0])
        item,=prefs.list_items()
        self.assertEqual((item['status'],item['projects']),('active',3))
        with prefs._db(True) as db:
            facts.invalidate(db,ids[0])
        item,=prefs.list_items()
        self.assertEqual((item['status'],item['projects']),('candidate',2))

    def test_worker_reaches_learning_after_comparison_without_runtime_import_errors(self):
        learning.configure(True)
        facts.activate()
        with patch.object(service,'_heartbeat'),patch.object(facts,'repair_paused_once'), \
             patch.object(manual,'tick',return_value=False),patch.object(facts,'scan_once'), \
             patch.object(comparison,'sweep_once',return_value=0) as compare, \
             patch.object(learning,'drain_once',return_value=0) as drain, \
             patch.object(manual,'finish'),patch.object(service.activity,'record') as record:
            self.assertEqual(service.run(once=True),0)
        compare.assert_called_once()
        drain.assert_called_once()
        record.assert_not_called()


class IndependentModelTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path=Path(__file__).resolve().parents[1]/'model_settings/llm_settings.py'
        spec=importlib.util.spec_from_file_location('fixture_model_manager',path)
        self.manager=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.manager)
        state=self.manager.load(self.root)
        state.update(preferences='zhipu-flash',dsh_preferences='silicon-glm9')
        self.manager.atomic(self.manager.state_path(self.root),state)

    def test_model_selections_are_independent(self):
        self.assertEqual(self.manager.selected(None,'preferences',self.root)['id'],'zhipu-flash')
        self.assertEqual(self.manager.selected(None,'dsh_preferences',self.root)['id'],'silicon-glm9')

    def test_missing_dsh_binding_does_not_inherit_codex(self):
        state=self.manager.load(self.root)
        state.pop('dsh_preferences')
        self.manager.atomic(self.manager.state_path(self.root),state)
        self.assertIsNone(self.manager.selected(None,'dsh_preferences',self.root))

    def test_reading_selection_does_not_change_stored_configuration(self):
        path=self.manager.state_path(self.root)
        before=path.read_bytes()
        self.manager.selected(None,'dsh_preferences',self.root)
        self.assertEqual(path.read_bytes(),before)

    def test_source_model_uses_only_dsh_scope(self):
        path=Path(llm.__file__)
        text=path.read_text('utf8')
        self.assertIn("selected(None, 'dsh_preferences')",text)
        self.assertNotIn("selected(None, 'preferences')",text)

    def test_legacy_save_all_preserves_independent_dsh_selection(self):
        state=self.manager.load(self.root)
        selection={s:'default' for s in self.manager.SCOPES}
        selection['preferences']='zhipu-flash'
        with patch.object(self.manager,'credential',return_value='synthetic'), \
             patch.object(self.manager,'summary',return_value={'ok':True}):
            self.manager.save_all(dict(target='global',revision=state['revision'],selection=selection),self.root)
        updated=self.manager.load(self.root)
        self.assertEqual(updated['dsh_preferences'],'silicon-glm9')
        self.assertEqual(updated['preferences'],'zhipu-flash')

    def test_saving_dsh_selection_does_not_change_codex_or_project_models(self):
        state=self.manager.load(self.root)
        with patch.object(self.manager,'credential',return_value='synthetic'), \
             patch.object(self.manager,'summary',return_value={'ok':True}):
            self.manager.save(dict(target='global',scope='dsh_preferences',profile='default',revision=state['revision']),self.root)
        updated=self.manager.load(self.root)
        self.assertEqual(updated['dsh_preferences'],'default')
        self.assertEqual(updated['preferences'],state['preferences'])
        self.assertEqual(updated['project_models'],state['project_models'])


if __name__=='__main__':
    unittest.main()
