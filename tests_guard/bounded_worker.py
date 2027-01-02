"""Test-only launcher that installs the bounded pair before worker asyncio.run.

Usage is python -I bounded_worker.py --worker-file ABSOLUTE_DSH_WORKER --bootstrap ABSOLUTE_FIXTURE.
The caller must explicitly select MEMORY_GUARD_TEST_SOCKETPAIR=bounded-v1.
"""
import argparse
import importlib.util
from pathlib import Path
import runpy
import sys

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--worker-file',type=Path,default=Path(__file__).resolve().parents[1]/'memory_guard/dsh_worker.py')
args,remaining=parser.parse_known_args()
target=args.worker_file
if not target.is_absolute() or not target.is_file() or target.name!='dsh_worker.py' or target.parent.name!='memory_guard':
    parser.error('expected the explicit existing project worker source')
helper=Path(__file__).with_name('windows_test_sockets.py')
spec=importlib.util.spec_from_file_location('_guard_test_socketpair',helper)
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
if module.install() is not True:
    parser.error('explicit bounded Windows test socketpair mode required')
sys.argv=[str(target),*remaining]
runpy.run_path(str(target),run_name='__main__')
