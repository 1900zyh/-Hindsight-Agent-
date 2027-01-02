"""Test-only maintenance worker entry with fixed sibling socket support."""
import faulthandler,importlib.util,os,runpy
from pathlib import Path
if os.environ.get('MEMORY_GUARD_TEST_SOCKETPAIR')=='bounded-v1':
    helper=Path(__file__).with_name('windows_test_sockets.py')
    spec=importlib.util.spec_from_file_location('owned_test_sockets',helper)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    if module.install() is not True:raise RuntimeError('Selected test socketpair unavailable')
with (Path.cwd()/'worker-trace.txt').open('w',encoding='utf8')as trace:
    faulthandler.enable(file=trace);faulthandler.dump_traceback_later(15,repeat=True,file=trace)
    runpy.run_path(str(Path(__file__).resolve().parents[1]/'memory_guard/dsh_worker.py'),run_name='__main__')
