"""Text contracts and unchanged evidence presentation. No model calls."""
import json
import unittest
from memory_guard.answers import ANSWER_RULES,present,task_view

class AnswerRules(unittest.TestCase):
 def test_explicit_format_precedes_default_brevity_and_unknown_explanation(self):
  self.assertIn('输出格式、字段及字数优先',ANSWER_RULES)
  self.assertIn('固定未知用语时，不附解释或额外标点',ANSWER_RULES)
  self.assertIn('证据不足且未指定精确未知格式时',ANSWER_RULES)
 def test_scoped_status_and_task_constraints_are_explicit_without_new_permission(self):
  self.assertIn('对象、环境、分支、构建、尝试和时间范围',ANSWER_RULES)
  self.assertIn('已核实进度、下一步、阻塞和仍生效的限制',ANSWER_RULES)
  self.assertIn('未记录的范围不补造',ANSWER_RULES)
  self.assertIn('历史许可和检查点也不能作为当前操作授权',ANSWER_RULES)
  self.assertIn('多个未完成任务只列名称并请用户选择',ANSWER_RULES)
 def test_present_preserves_scope_and_evidence_exactly(self):
  record={'对象':'atlas / acceptance / staging / release / build-24 / 3','状态':'已核验','值':'失败',
    '依据':['test-original'],'修订':'test-event-4'}
  context=json.dumps(record,ensure_ascii=False)
  output=present(context,'现在验收如何？',budget=2400)
  self.assertEqual(json.loads(output.splitlines()[-1]),record)
  self.assertNotIn('production',output)
 def test_task_projection_preserves_constraint_and_cannot_grant_execution(self):
  summary={'task_id':'job-6','progress':'表格已完成','next':'核对键盘路径','constraints':['禁止发布'],
    'blocked':'缺少验收记录','build':'build-24','attempt':'3'}
  result=task_view({'status':'ready','summary':summary,'execute':False})
  self.assertEqual(result['summary'],summary)
  self.assertIs(result['execute'],False)
  self.assertEqual(result['任务状态'],'当前进行中')
 def test_unknown_and_multiple_task_views_keep_their_distinct_status(self):
  unknown=present('查询超时，当前状态待核验。','只答结果，缺资料仅答待核验。')
  self.assertIn('查询超时',unknown)
  choose=task_view({'status':'choose','summary':['任务甲','任务乙'],'execute':False})
  self.assertEqual(choose['任务状态'],'等待选择')
  self.assertEqual(choose['summary'],['任务甲','任务乙'])
  self.assertIs(choose['execute'],False)

if __name__=='__main__':unittest.main(verbosity=2)
