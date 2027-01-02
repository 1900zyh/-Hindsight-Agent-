"""Explicit process-local bounded socketpair for Windows test runners only.

The default socketpair and installed Python are never modified on disk.
Selected by MEMORY_GUARD_TEST_SOCKETPAIR=bounded-v1 in a synthetic test process.
Connection setup failures remain test failures after eight bounded attempts.
"""
import os
import socket
import sys

KEY = 'MEMORY_GUARD_TEST_SOCKETPAIR'
MODE = 'bounded-v1'
ORIGINAL = socket.socketpair
STATS = dict(calls=0, retries=0, failures=0)

def bounded_socketpair(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0):
    if family not in (socket.AF_INET, socket.AF_INET6):
        raise ValueError('test socketpair supports only loopback IP families')
    if type != socket.SOCK_STREAM or proto != 0:
        raise ValueError('test socketpair requires stream protocol zero')
    STATS['calls'] += 1
    host = '127.0.0.1' if family == socket.AF_INET else '::1'
    for attempt in range(8):
        listener = socket.socket(family, type, proto)
        client = server = None
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.settimeout(2)
            listener.bind((host, 0))
            listener.listen(1)
            client = socket.socket(family, type, proto)
            client.settimeout(2)
            client.connect(listener.getsockname())
            server, peer = listener.accept()
            server.settimeout(2)
            if peer != client.getsockname() or client.getpeername() != server.getsockname():
                raise OSError('test socketpair peer identity mismatch')
            server.sendall(b'G')
            if client.recv(1) != b'G':
                raise OSError('test socketpair server handshake mismatch')
            client.sendall(b'R')
            if server.recv(1) != b'R':
                raise OSError('test socketpair client handshake mismatch')
            server.settimeout(None)
            client.settimeout(None)
            return server, client
        except (TimeoutError, ConnectionError) as error:
            if server is not None:
                server.close()
            if client is not None:
                client.close()
            if attempt == 7:
                STATS['failures'] += 1
                raise TimeoutError('bounded Windows test socketpair exhausted eight attempts') from error
            STATS['retries'] += 1
        except BaseException:
            if server is not None:
                server.close()
            if client is not None:
                client.close()
            raise
        finally:
            listener.close()

def install():
    if os.environ.get(KEY) != MODE:
        return False
    if sys.platform != 'win32':
        raise RuntimeError('bounded Windows test socketpair selected on another platform')
    if socket.socketpair is bounded_socketpair:
        return True
    if socket.socketpair is not ORIGINAL:
        raise RuntimeError('test socketpair already replaced')
    socket.socketpair = bounded_socketpair
    return True
