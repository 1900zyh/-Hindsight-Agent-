"""No-database actual unittest records and strict report parsing controls."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from tests_guard.structured_results import CompletionRunner, ENVIRONMENT_KEY, PREFIX, completed_tests
from tests_guard.report import suite


class StructuredResultsTests(unittest.TestCase):
    nonce = 'a' * 32

    def run_fixture(self, mode='success'):
        def body(case):
            if mode == 'failure': case.fail('synthetic failure')
            if mode == 'error': raise ValueError('synthetic error')
            if mode == 'skip': case.skipTest('synthetic skip')
            if mode == 'subtest':
                with case.subTest(label='synthetic'):case.assertEqual(1, 2)
        method = unittest.expectedFailure(body) if mode in ('expected-failure','unexpected-success') else body
        if mode == 'expected-failure':
            def fail(case):case.fail('expected synthetic')
            method = unittest.expectedFailure(fail)
        probe = type('CompletionProbe',(unittest.TestCase,),{'test_probe':method,'__module__':__name__})
        output = StringIO()
        with patch.dict(os.environ,{ENVIRONMENT_KEY:self.nonce}):
            result = CompletionRunner(stream=output, verbosity=2).run(unittest.TestSuite([probe('test_probe')]))
        return result, output.getvalue()

    def records(self, output):
        return [json.loads(line[len(PREFIX):]) for line in output.splitlines() if line.startswith(PREFIX)]

    def compose(self, records, total=1):
        return '\n'.join(PREFIX+json.dumps(record) for record in records)+f'\nRan {total} test in 0.1s\nOK\n'

    def test_real_success_emits_inventory_actual_success_and_terminal(self):
        result, output = self.run_fixture()
        self.assertTrue(result.wasSuccessful())
        records = self.records(output)
        self.assertEqual([row['phase'] for row in records],['begin','success','end'])
        self.assertEqual(completed_tests(output,self.nonce,1),records[0]['tests'])

    def test_actual_failure_error_skip_expected_and_unexpected_never_pass(self):
        for mode in ('failure','error','skip','expected-failure','unexpected-success','subtest'):
            with self.subTest(mode=mode):
                result, output = self.run_fixture(mode)
                with self.assertRaises(ValueError):completed_tests(output,self.nonce,1)

    def test_warning_in_human_line_keeps_success_bound_to_callback(self):
        _, output = self.run_fixture()
        # Only the ordinary human-facing description line is split.
        changed = output.replace(' ... ok',' ... Executing <Task synthetic> took 0.109 seconds\nok')
        self.assertIn('0.109',changed)
        self.assertEqual(completed_tests(changed,self.nonce,1),completed_tests(output,self.nonce,1))

    def test_no_protocol_retains_legacy_selection(self):
        self.assertIsNone(completed_tests('test_a (__main__.A.test_a) ... ok\nRan 1 test in 0.1s\nOK\n',self.nonce,1))

    def test_missing_duplicate_extra_and_out_of_order_records_reject(self):
        _, output = self.run_fixture();rows=self.records(output)
        variants=[rows[1:],rows[:-1],[rows[0],rows[-1]],rows+[rows[-1]],
                  [rows[0],rows[1],rows[1],rows[-1]],[rows[1],rows[0],rows[-1]]]
        for variant in variants:
            with self.subTest(variant=variant),self.assertRaises(ValueError):
                completed_tests(self.compose(variant),self.nonce,1)

    def test_schema_nonce_and_inventory_mismatches_reject(self):
        _, output=self.run_fixture();rows=self.records(output)
        mutations=[lambda x:x[1].update(nonce='b'*32),lambda x:x[0].update(extra=True),
                   lambda x:x[0].update(tests=x[0]['tests']*2),lambda x:x[1].update(test='other.C.test_wrong'),
                   lambda x:x[1].update(sequence=True),lambda x:x[-1].update(skipped=True),
                   lambda x:x[-1].update(tests_run=2),lambda x:x[-1].update(failures=1)]
        for mutate in mutations:
            changed=deepcopy(rows);mutate(changed)
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                completed_tests(self.compose(changed),self.nonce,1)

    def test_duplicate_json_fields_and_malformed_record_reject(self):
        for output in (PREFIX+'{"format":"one","format":"two"}',PREFIX+'invalid'):
            with self.subTest(output=output),self.assertRaises(ValueError):completed_tests(output,self.nonce,1)

    def test_missing_or_multiple_unittest_totals_reject(self):
        _, output=self.run_fixture()
        for changed in (output+'\nRan 1 test in 0.1s\n',output.replace('Ran 1 test in ','No total ')):
            with self.subTest(changed=changed),self.assertRaises(ValueError):completed_tests(changed,self.nonce,1)

    def collect(self, output, *, code=0, name='pg_provider_cost', protocol=True):
        def run(args, **kwargs):
            nonce=kwargs['env'].get(ENVIRONMENT_KEY)
            self.assertEqual(nonce is not None, name.startswith('pg_'))
            body=output.replace(self.nonce,nonce) if protocol and nonce is not None else output
            body=body.replace(__name__+'.CompletionProbe','__main__.CompletionProbe')
            return subprocess.CompletedProcess(args,code,body)
        with patch('tests_guard.report.subprocess.run',side_effect=run),redirect_stdout(StringIO()),redirect_stderr(StringIO()):
            return suite(name,[],{})

    def test_report_accepts_exact_metadata_protocol_with_split_human_line(self):
        _, output=self.run_fixture();output=output.replace(' ... ok',' ... arbitrary preserved diagnostic\nok')
        value=self.collect(output)
        self.assertEqual(value['count'],1)
        self.assertEqual(value['tests'],['pg_provider_cost.CompletionProbe.test_probe'])

    def test_report_nonzero_exit_or_forged_nonce_or_missing_record_reject(self):
        _, output=self.run_fixture()
        for code,body,protocol in ((1,output,True),(0,output,False),(0,self.compose(self.records(output)[:-1]),True)):
            with self.subTest(code=code,protocol=protocol),self.assertRaises(RuntimeError):
                self.collect(body,code=code,protocol=protocol)

    def test_legacy_unrecognized_warning_is_still_rejected(self):
        with self.assertRaises(RuntimeError):
            self.collect('test_a (__main__.A.test_a) ... Executing <Task synthetic> took 0.109 seconds\nok\nRan 1 test in 0.1s\nOK\n')

    def test_report_parent_environment_is_not_mutated(self):
        _, output=self.run_fixture();environment={'KEEP':'fixed'}
        def run(args,**kwargs):
            self.assertIsNot(kwargs['env'],environment)
            return subprocess.CompletedProcess(args,0,output.replace(self.nonce,kwargs['env'][ENVIRONMENT_KEY]).replace(__name__+'.CompletionProbe','__main__.CompletionProbe'))
        with patch('tests_guard.report.subprocess.run',side_effect=run),redirect_stdout(StringIO()):
            suite('pg_provider_cost',[],environment)
        self.assertEqual(environment,{'KEEP':'fixed'})
        _, output=self.run_fixture()
        stripped='\n'.join(line for line in output.splitlines()if not line.startswith(PREFIX))
        with self.assertRaises(RuntimeError):self.collect(stripped)
        with self.assertRaises(RuntimeError):self.collect(stripped,name='pg_codex_app_abrupt')


if __name__=='__main__':unittest.main(verbosity=2)
