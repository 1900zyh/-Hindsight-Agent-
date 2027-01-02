"""Actual native CLI explicit fresh technical subtask and return limits.

No PostgreSQL or external provider is used. The group prefix follows the
existing real-process report grouping. Startup approval is supplied explicitly.
"""
import argparse,json,sys,unittest
from pathlib import Path
from .codex_subtask_scope_probe import run_case
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--cli',required=True,type=Path);parser.add_argument('--package',required=True,type=Path)
parser.add_argument('--output-root',required=True,type=Path);parser.add_argument('--startup-manifest',required=True,type=Path)
parser.add_argument('--expected-cli-version',required=True);parser.add_argument('--expected-cli-sha256',required=True)
options=parser.parse_args()
class NativeTechnicalScope(unittest.TestCase):
 evidence=[]
 def exercise(self,mode):
  result=run_case(options,mode)
  self.evidence.append(dict(result,stage='codex-native-technical-subtask-scope',synthetic=True,real_model_calls=0,formal_deployment=False))
 def test_M078_explicit_fresh_technical_prompt_and_canonical_return(self):self.exercise('fresh-allowed')
 def test_M078_inherited_fork_refused_before_native_spawn(self):self.exercise('fork-denied')
 def test_M078_extra_personal_return_refused_before_any_sse_bytes(self):self.exercise('return-denied')
if __name__=='__main__':
 result=unittest.main(argv=[sys.argv[0]],verbosity=2,exit=False).result
 if not result.wasSuccessful()or result.skipped:raise SystemExit(1)
 for row in NativeTechnicalScope.evidence:print('# guard-evidence '+json.dumps(row,ensure_ascii=False))
