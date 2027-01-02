
import os as _test_os
if _test_os.environ.get('MEMORY_GUARD_TEST_SOCKETPAIR') == 'bounded-v1':
    from .windows_test_sockets import install as _test_install_socketpair
    _test_install_socketpair()
