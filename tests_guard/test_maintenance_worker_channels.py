"""Private maintenance channels do not acquire read-pair capabilities."""
import asyncio
import unittest
from types import SimpleNamespace

from memory_guard.dsh_worker import ProjectWorker

class MaintenanceChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker=ProjectWorker(__file__)
        self.worker.started=True
        self.worker.maintenance_binding=object()

    def test_dedicated_channel_opens_without_read_factory_and_is_retired_on_close(self):
        self.worker.open_channel(1)
        self.assertEqual(self.worker.open_channels,{1})
        self.assertIsNone(self.worker.read_channels)
        self.worker.close_channel(1)
        self.assertEqual(self.worker.open_channels,set())
        with self.assertRaises(ValueError):self.worker.open_channel(1)

    def test_default_worker_without_reads_or_maintenance_refuses_channel(self):
        self.worker.maintenance_binding=None
        with self.assertRaises(ValueError):self.worker.open_channel(1)
        self.assertEqual(self.worker.open_channels,set())

    def test_before_ready_and_invalid_channel_are_rejected(self):
        self.worker.started=False
        with self.assertRaises(ValueError):self.worker.open_channel(1)
        self.worker.started=True
        for value in(None,0,True,-1,'1'):
            with self.subTest(value=value),self.assertRaises(ValueError):self.worker.open_channel(value)

    def test_closing_dedicated_channel_does_not_retire_sibling(self):
        self.worker.open_channel(1);self.worker.open_channel(2)
        self.worker.close_channel(1)
        self.assertEqual(self.worker.open_channels,{2})

    async def test_maintenance_request_without_open_channel_refuses_before_dispatch(self):
        sent=[]
        self.worker.permissions.activate()
        async def permitted():return True
        self.worker.permissions.recheck_parent=permitted
        async def send(value,**kwargs):sent.append(value)
        self.worker.send=send
        frame=dict(id=1,operation='maintenance',payload=dict(operation='step',input={}),channel=1,epoch=1)
        self.worker.permissions.add(frame)
        await self.worker.execute(frame)
        self.assertEqual(len(sent),1);self.assertTrue(sent[0]['failed'])
        self.assertNotIn(1,self.worker.tasks)

    async def test_read_request_on_maintenance_only_channel_refuses_without_read_factory(self):
        self.worker.open_channel(1);sent=[]
        self.worker.permissions.activate()
        async def permitted():return True
        self.worker.permissions.recheck_parent=permitted
        async def send(value,**kwargs):sent.append(value)
        self.worker.send=send
        frame=dict(id=1,operation='read',payload=dict(scope={},operation='context',query='',pair='p'),channel=1,epoch=1)
        self.worker.permissions.add(frame)
        await self.worker.execute(frame)
        self.assertEqual(len(sent),1);self.assertTrue(sent[0]['failed'])

if __name__=='__main__':unittest.main(verbosity=2)
