import importlib.util
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

path = Path(__file__).with_name('windows_test_sockets.py')
spec = importlib.util.spec_from_file_location('guard_test_sockets', path)
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

class BoundedTestSockets(unittest.TestCase):
    def test_default_does_not_install(self):
        with patch.dict(os.environ, {}, clear=True):
            before = socket.socketpair
            self.assertFalse(helper.install())
            self.assertIs(socket.socketpair, before)

    def test_wrong_family_type_protocol_rejected(self):
        for args in ((-1,), (socket.AF_INET, socket.SOCK_DGRAM), (socket.AF_INET,socket.SOCK_STREAM,1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                helper.bounded_socketpair(*args)

    def test_all_timeouts_remain_failure_and_close_every_socket(self):
        created=[]
        class Endpoint:
            def __init__(self,*args):created.append(self);self.closed=False
            def setsockopt(self,*args):pass
            def settimeout(self,*args):pass
            def bind(self,*args):pass
            def listen(self,*args):pass
            def getsockname(self):return ('127.0.0.1',1)
            def connect(self,*args):raise TimeoutError('fixture timeout')
            def close(self):self.closed=True
        with patch.object(helper.socket,'socket',Endpoint):
            with self.assertRaisesRegex(TimeoutError,'eight attempts'):
                helper.bounded_socketpair()
        self.assertEqual(len(created),16)
        self.assertTrue(all(s.closed for s in created))

    def test_success_is_bidirectional_real_loopback(self):
        a,b=helper.bounded_socketpair()
        try:
            a.settimeout(2);b.settimeout(2)
            a.sendall(b'left');self.assertEqual(b.recv(4),b'left')
            b.sendall(b'right');self.assertEqual(a.recv(5),b'right')
        finally:a.close();b.close()

if __name__=='__main__':unittest.main(verbosity=2)
