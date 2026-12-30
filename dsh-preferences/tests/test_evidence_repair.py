"""Synthetic long fact paragraphs and bounded, exact-quote correction."""
import copy
import json
import unittest
from unittest.mock import Mock,patch
import test_parity_llm as test_llm
from dsh_prefs import llm

SID=test_llm.SID


def reply(data):
    return dict(choices=[dict(finish_reason='stop',message=dict(content=json.dumps(data,ensure_ascii=False)))])


class EvidenceRepairTests(unittest.TestCase):
    def test_fact_conditions_do_not_leak_between_unrelated_preferences(self):
        source='用户要求今后交付附复现步骤,回答使用简体中文,未经明确同意不要打包成安装程序'
        row=test_llm.result(text='交付时附复现步骤。',evidence='今后交付附复现步骤')
        messages=[dict(id=SID,text=source)]
        with self.assertRaisesRegex(llm.ModelError,'lost_condition'):llm.validate(dict(preferences=[row]),messages)
        result=llm.validate(dict(preferences=[row]),messages,facts=True)
        self.assertEqual(len(result),1);self.assertFalse(result[0]['explicit'])

    def test_fact_quote_must_still_preserve_its_own_conditions(self):
        source='用户要求未经明确同意不要打包成安装程序'
        row=test_llm.result(text='不要打包成安装程序。',evidence=source)
        with self.assertRaisesRegex(llm.ModelError,'lost_condition'):
            llm.validate(dict(preferences=[row]),[dict(id=SID,text=source)],facts=True)

    def test_original_user_verification_rejects_condition_omitted_by_fact_quote(self):
        from dsh_prefs import facts
        source='以后交付都附复现步骤，除非我明确要求省略。'
        row=test_llm.result(text='交付附复现步骤。',evidence='以后交付都附复现步骤')
        provisional=llm.validate(dict(preferences=[row]),[dict(id=SID,text=source)],facts=True)
        original=dict(id=SID,text=source,at=1)
        transport=Mock(return_value=reply(dict(preferences=[row])))
        with patch.object(facts,'source',return_value={'session':'synthetic'}):
            with self.assertRaisesRegex(llm.ModelError,'lost_condition'):
                facts.verify(provisional,[dict(id=SID)],resolve=lambda *_:[original],
                             extractor=lambda messages:llm.extract(messages,transport=transport))

    def test_repair_changes_only_the_quote_and_keeps_all_candidates(self):
        source='用户要求今后报告使用纯文本格式,回答附复现步骤'
        first=test_llm.result(text='报告使用纯文本格式。',evidence='以后报告应使用纯文本格式')
        second=test_llm.result(topic='delivery_steps',text='回答附复现步骤。',evidence='回答附复现步骤')
        original=dict(preferences=[first,second]);saved=copy.deepcopy(original)
        transport=Mock(side_effect=[reply(original),reply(dict(repairs=[dict(index=0,source_id=SID,evidence='今后报告使用纯文本格式')]))])
        result=llm.extract([dict(id=SID,text=source)],facts=True,transport=transport)
        self.assertEqual(len(result),2);self.assertEqual(result[0]['evidence'],'今后报告使用纯文本格式')
        self.assertEqual(result[0]['text'],first['text']);self.assertEqual(original,saved)
        self.assertEqual(transport.call_count,2)
        request=json.loads(transport.call_args.args[0]['messages'][1]['content'])
        self.assertEqual([r['index'] for r in request['requests']],[0])

    def test_bad_or_missing_repairs_remain_failures_without_looping(self):
        source='用户要求今后报告使用纯文本格式'
        row=test_llm.result(text='报告使用纯文本格式。',evidence='以后报告使用纯文本格式')
        repairs=[[],[dict(index=0,source_id=SID,evidence='编造的原话')],
                 [dict(index=1,source_id=SID,evidence='今后报告使用纯文本格式')],
                 [dict(index=0,source_id='b'*64,evidence='今后报告使用纯文本格式')],
                 [dict(index=0,source_id=SID,evidence='')],
                 [dict(index=0,source_id=SID,evidence='今后报告使用纯文本格式',text='未经授权改正文')]]
        for values in repairs:
            with self.subTest(values=values):
                transport=Mock(side_effect=[reply(dict(preferences=[row])),reply(dict(repairs=values))])
                with self.assertRaises(llm.ModelError):llm.extract([dict(id=SID,text=source)],facts=True,transport=transport)
                self.assertEqual(transport.call_count,2)

    def test_direct_user_evidence_is_never_auto_repaired(self):
        transport=Mock(return_value=reply(dict(preferences=[test_llm.result(evidence='编造证据') ])))
        with self.assertRaises(llm.ModelError):llm.extract([dict(id=SID,text=test_llm.SOURCE)],transport=transport)
        self.assertEqual(transport.call_count,1)

    def test_upstream_rate_limit_during_repair_is_preserved(self):
        row=test_llm.result(evidence='编造证据')
        transport=Mock(side_effect=[reply(dict(preferences=[row])),llm.ModelError('rate_limited',120)])
        with self.assertRaises(llm.ModelError) as caught:
            llm.extract([dict(id=SID,text=test_llm.SOURCE)],facts=True,transport=transport)
        self.assertEqual((caught.exception.reason,caught.exception.retry_after),('rate_limited',120))

    def test_already_valid_fact_uses_one_request(self):
        transport=Mock(return_value=reply(dict(preferences=[test_llm.result()])))
        self.assertEqual(len(llm.extract([dict(id=SID,text=test_llm.SOURCE)],facts=True,transport=transport)),1)
        self.assertEqual(transport.call_count,1)


if __name__=='__main__':unittest.main()
