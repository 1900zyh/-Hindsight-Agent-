"""Run one real engine test suite on a new loopback-only PostgreSQL cluster."""
import argparse
import json
import logging
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

from .pg_refresh import _cluster


def restrict_network(port):
    def offline(event, args):
        if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', port):
            if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None):
                return
            raise PermissionError('Only the isolated PostgreSQL port is allowed')
        if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
            raise PermissionError('DNS disabled for this test')

    sys.addaudithook(offline)


def run_isolated(case, description, *, metadata=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('--pg-bin', required=True, type=Path)
    if getattr(case, 'trace_first', False):
        parser.add_argument('--package', type=Path, default=os.environ.get('MEMORY_GUARD_TEST_PACKAGE'),
                            help='local coding-agents package for the isolated client readback')
    options = parser.parse_args()
    if getattr(case, 'trace_first', False):
        if options.package is None:
            parser.error('--package is required for client readback')
        case.package = options.package.resolve(strict=True)
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
                       HINDSIGHT_API_MIGRATION_CONCURRENCY='1', HINDSIGHT_API_MIGRATION_ISOLATION='false',
                       HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false', HINDSIGHT_API_LLM_MAX_RETRIES='0',
                       HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false', HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
                       HINDSIGHT_API_CONSOLIDATION_MAX_ATTEMPTS='1',
                       PYTHON_DOTENV_DISABLED='1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    if metadata:
        environment['HINDSIGHT_API_LLM_TRACE_DETAIL'] = 'metadata'
        from .structured_results import ENVIRONMENT_KEY
        if ENVIRONMENT_KEY in os.environ:
            environment[ENVIRONMENT_KEY] = os.environ[ENVIRONMENT_KEY]
    with patch.dict(os.environ, environment, clear=True), _cluster(options.pg_bin.resolve()) as database:
        case.database = database
        case.pg_bin = options.pg_bin.resolve()
        os.environ.update({key: str(database[0].parent) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA')})

        restrict_network(database[1]['port'])
        logging.basicConfig(level=logging.ERROR)
        runner_options = {}
        if metadata:
            from .structured_results import CompletionRunner
            runner_options['testRunner'] = CompletionRunner
        program = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False, **runner_options)
        if not program.result.wasSuccessful() or program.result.skipped:
            sys.exit(1)
    for record in case.evidence:
        print('# guard-evidence ' + json.dumps(record, ensure_ascii=False))
