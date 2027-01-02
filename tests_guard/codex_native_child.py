"""Portable A/B native child-hook test against an explicit CLI and package.

Runs the current adapter and a reviewed Git adapter in separate temporary
profiles. Responses are canned. Source fixtures contain no captured transcript,
host instruction, user path, provider credential or model output. Runtime
requests stay in the caller's temporary output directory for verification.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import sys
import importlib.util
_spec=importlib.util.spec_from_file_location('codex_child_linkage',Path(__file__).with_name('codex_child_linkage.py'))
_linkage=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_linkage)

BASELINE_COMMIT = '7a15ddabc8798db3e399f14ca282c0eed241a42b'
BASELINE_BLOB = 'c80e605d25296266fc1980ed9c22f759d5b9ea9f'
BASELINE_SHA256 = '86d7a05ee8c5025677ba0dd0ade6423fa64e4410c7ecd6319e7ac7ddaf86c608'


def _absolute_adapter(source, repository):
    value = source.replace("'./identity.mjs'", repr((repository / 'memory_guard/bridge/identity.mjs').as_uri()))
    value = value.replace("'./gateway.mjs'", repr((repository / 'memory_guard/bridge/gateway.mjs').as_uri()))
    descriptor, filename = tempfile.mkstemp(prefix='codex-adapter-', suffix='.mjs')
    os.close(descriptor)
    path = Path(filename)
    path.write_text(value, encoding='utf8')
    return path


def _run_case(*, runner, repository, cli, package, output_root, adapter, label, expected_cli_version, expected_cli_sha256):
    environment = {key: value for key, value in os.environ.items()
                   if key.upper() in {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
    command = [
        sys.executable, '-I', '-B', '-X', 'utf8', str(runner), '--repository', str(repository), '--cli', str(cli), '--package', str(package),
        '--adapter', str(adapter), '--output-root', str(output_root), '--run-id', label,
        '--expected-cli-version', expected_cli_version, '--expected-cli-sha256', expected_cli_sha256,
    ]
    result = subprocess.run(command, cwd=repository, env=environment, capture_output=True,
                            encoding='utf8', timeout=90, check=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
    if not rows:
        raise AssertionError(f'no native-child receipt for {label}')
    receipt = rows[0]
    if (receipt.get('exit_code') != 0 or receipt.get('actual_cli') is not True or
            receipt.get('real_model_calls') != 0 or receipt.get('request_count') != 4 or
            receipt.get('cli', {}).get('cli_sha256') != expected_cli_sha256 or
            receipt.get('cli', {}).get('cli_binary_unchanged') is not True):
        raise AssertionError(f'incomplete native-child receipt for {label}')
    if receipt.get('actual_child_established') is not True:
        raise AssertionError(f'CLI did not establish a child thread for {label}')
    if receipt.get('child_read_calls') != (1 if label == 'baseline' else 0):
        raise AssertionError(f'child read count changed unexpectedly for {label}')
    if receipt.get('child_model_marker_count') != (1 if label == 'baseline' else 0):
        raise AssertionError(f'child model marker changed unexpectedly for {label}')
    if receipt.get('parent_read_calls') != 2:
        raise AssertionError(f'parent read count changed unexpectedly for {label}')
    _linkage.verify_linkage(receipt['native_linkage'],expected_child_reads=1 if label=='baseline' else 0)
    return receipt


def run_native_child_ab(*, repository, cli, package, output_root, expected_cli_version,
                        expected_cli_sha256, baseline_ref=BASELINE_COMMIT):
    repository = Path(repository).resolve(strict=True)
    cli = Path(cli).resolve(strict=True)
    package = Path(package).resolve(strict=True)
    output_root = Path(output_root).resolve(strict=True)
    runner = (Path(__file__).resolve().parent / 'codex_native_child_runner.py').resolve(strict=True)
    current = (repository / 'memory_guard/bridge/adapters.mjs').resolve(strict=True)
    baseline_commit = subprocess.check_output(['git', 'rev-parse', '--verify', baseline_ref+'^{commit}'],
                                             cwd=repository).decode('ascii').strip()
    baseline_blob = subprocess.check_output(['git', 'rev-parse',
        baseline_commit+':memory_guard/bridge/adapters.mjs'], cwd=repository).decode('ascii').strip()
    baseline_bytes = subprocess.check_output(
        ['git', 'show', baseline_commit+':memory_guard/bridge/adapters.mjs'], cwd=repository)
    if baseline_blob != BASELINE_BLOB or hashlib.sha256(baseline_bytes).hexdigest() != BASELINE_SHA256:
        raise AssertionError('baseline adapter differs from the reviewed negative control')
    baseline_text = baseline_bytes.decode('utf8')
    baseline = _absolute_adapter(baseline_text, repository)
    try:
        before = hashlib.sha256(current.read_bytes()).hexdigest()
        old = _run_case(runner=runner, repository=repository, cli=cli, package=package,
                        output_root=output_root, adapter=baseline, label='baseline',
                        expected_cli_version=expected_cli_version, expected_cli_sha256=expected_cli_sha256)
        now = _run_case(runner=runner, repository=repository, cli=cli, package=package,
                        output_root=output_root, adapter=current, label='current',
                        expected_cli_version=expected_cli_version, expected_cli_sha256=expected_cli_sha256)
        if hashlib.sha256(current.read_bytes()).hexdigest() != before:
            raise AssertionError('current adapter changed during A/B run')
        return dict(status='passed', tests=2, baseline=old, current=now, real_model_calls=0,
                    current_adapter_sha256=before, baseline_source='git show', baseline_commit=baseline_commit,
                    baseline_blob=baseline_blob, baseline_sha256=BASELINE_SHA256,
                    child_event='actual CLI spawn_agent plus wait_agent',
                    limitation='Canned Responses and synthetic reader callback. No model or formal Desktop claim.')
    finally:
        try: baseline.unlink()
        except FileNotFoundError: pass


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--repository', required=True, type=Path)
    parser.add_argument('--codex-cli', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--output-root', required=True, type=Path)
    parser.add_argument('--expected-cli-version', required=True)
    parser.add_argument('--expected-cli-sha256', required=True)
    parser.add_argument('--baseline-ref', default=BASELINE_COMMIT,
                        help='explicit Git ref with the exact reviewed negative-control blob')
    args = parser.parse_args()
    print(json.dumps(run_native_child_ab(repository=args.repository, cli=args.codex_cli,
        package=args.package, output_root=args.output_root, expected_cli_version=args.expected_cli_version,
        expected_cli_sha256=args.expected_cli_sha256, baseline_ref=args.baseline_ref), ensure_ascii=False))
