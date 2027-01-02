"""Compact protocol tests, with authored requests and scripted decisions."""
from copy import deepcopy
import unittest
from memory_guard.ledger import fingerprint
from memory_guard.compact_reviewer import CompactSemanticReviewer
from memory_guard.semantic_pages import SemanticPageHost,CATEGORIES

def request(category='deployment'):
 attribute,kind=CATEGORIES[category]
 body=dict(format='semantic-page-review-v1',scope=dict(client='codex',project='fixture'),bank='fixture-bank',
  page='fixture-page',branch='',name='状态核验',content='alpha部署已复核。'+chr(10)+'当前结论已获原件支持！',
  reviewer_version='compact-v1',rules_version='rules-v1',revision=2,state=42,facts_digest='f'*64,
  evidence=[dict(source='original-1',version='r2',category=category,text='alpha部署核验原件',
   claim=dict(subject='alpha',attribute=attribute),kind=kind,document='original-document',fact='fact-id')])
 body['text']=body['name']+chr(10)+body['content'];body['candidate_digest']=fingerprint([body['name'],body['content']])
 return dict(body,input_binding=fingerprint(body))

async def supported(model_request):
 return dict(segments=[dict(verdict='supported',category=model_request['evidence'][0]['category'],evidence=[0]) for _ in model_request['segments']])

class CompactReviewer(unittest.IsolatedAsyncioTestCase):
 def setUp(self):self.adapter=CompactSemanticReviewer(supported,reviewer_version='compact-v1',rules_version='rules-v1')
 async def test_all_four_categories_expand_to_existing_strict_full_schema(self):
  host=SemanticPageHost.__new__(SemanticPageHost);host.reviewer_version='compact-v1';host.rules_version='rules-v1'
  for category in CATEGORIES:
   original=request(category);response=await self.adapter(original)
   self.assertEqual(len(host.validate_review(original,response)),64)
   self.assertEqual(''.join(row['text'] for row in response['segments']),original['text'])
   self.assertTrue(response['segments'][0]['text'].startswith(original['name']))
 async def test_host_indices_offsets_versions_and_original_quotes_are_not_model_output(self):
  seen=[]
  async def model(q):seen.append(deepcopy(q));return await supported(q)
  adapter=CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')
  original=request();response=await adapter(original)
  self.assertEqual(seen[0]['candidate'],{k:original[k] for k in ('name','content','text')})
  self.assertEqual(seen[0]['evidence'][0],dict(original['evidence'][0],index=0))
  self.assertEqual(''.join(seen[0]['segments']),original['text'])
  for row in response['segments']:
   self.assertEqual(row['text'],original['text'][row['start']:row['end']])
   self.assertEqual(row['evidence'][0],dict(source='original-1',version='r2',start=0,end=len(original['evidence'][0]['text']),quote=original['evidence'][0]['text']))
 async def test_missing_extra_unknown_contradicted_and_wrong_category_rows_are_refused(self):
  changes=[lambda r:r['segments'].pop(),lambda r:r['segments'].append(deepcopy(r['segments'][0])),
   lambda r:r.update(approved=True),lambda r:r['segments'][0].update(verdict='unknown'),
   lambda r:r['segments'][0].update(verdict='contradicted'),lambda r:r['segments'][0].update(category='general'),
   lambda r:r['segments'][0].update(category='acceptance'),lambda r:r['segments'][0].update(start=0),
   lambda r:r['segments'][0].pop('category'),lambda r:r['segments'][0].update(evidence=[])]
  for change in changes:
   async def model(q):
    result=await supported(q);change(result);return result
   with self.subTest(change=change),self.assertRaises(PermissionError):
    await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
 async def test_bool_float_negative_out_of_range_duplicate_or_text_evidence_indices_refused(self):
  for refs in ([True],[0.0],[-1],[1],[0,0],['0'],{},None):
   async def model(q):
    result=await supported(q);result['segments'][0]['evidence']=refs;return result
   with self.subTest(refs=refs),self.assertRaises(PermissionError):
    await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
 async def test_model_mutation_of_complete_candidate_or_source_inventory_is_rejected(self):
  for where in ('candidate','segments','evidence'):
   async def model(q):
    result=await supported(q)
    if where=='candidate':q['candidate']['content']='changed'
    elif where=='segments':q['segments'].pop()
    else:q['evidence'][0]['text']='changed'
    return result
   with self.subTest(where=where),self.assertRaises(PermissionError):
    await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
  for where in ('callback','version','original'):
   original=request();adapter=None
   async def model(q):
    result=await supported(q)
    if where=='callback':adapter._model=supported
    elif where=='version':adapter.reviewer_version='changed'
    else:original['content']='changed'
    return result
   adapter=CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')
   with self.subTest(where=where),self.assertRaises(PermissionError):await adapter(original)
 async def test_sync_callback_unparsed_text_truncated_json_and_invalid_response_never_repaired(self):
  for value in ('{"segments":[',None,[],dict()):
   async def model(q):return value
   with self.subTest(value=value),self.assertRaises(PermissionError):
    await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
  with self.assertRaises(PermissionError):
   await CompactSemanticReviewer(lambda q:{},reviewer_version='compact-v1',rules_version='rules-v1')(request())
 def test_changed_binding_versions_and_complete_candidate_are_rejected_before_model(self):
  changes=[lambda r:r.update(input_binding='0'*64),lambda r:r.update(text='summary'),
   lambda r:r.update(reviewer_version='other'),lambda r:r.update(rules_version='other')]
  for change in changes:
   original=request();change(original)
   with self.subTest(original=original),self.assertRaises(PermissionError):self.adapter.prepare(original)
  for change in (lambda r:r.update(name='x'*513),lambda r:r['evidence'].append(deepcopy(r['evidence'][0])),
   lambda r:r['evidence'][0].update(source=True),lambda r:r['evidence'][0].update(version=''),
   lambda r:r['evidence'][0].update(category='general'),lambda r:r['evidence'][0].update(kind='user')):
   original=request();change(original);original['text']=original['name']+chr(10)+original['content']
   original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items() if k!='input_binding'})
   with self.subTest(original=original),self.assertRaises(PermissionError):self.adapter.prepare(original)
 def test_host_long_segment_partition_and_limit_keep_complete_title_body_bytes(self):
  original=request();original['content']='汉'*1100;original['text']=original['name']+chr(10)+original['content']
  original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items() if k!='input_binding'})
  _,segments,outgoing=self.adapter.prepare(original)
  self.assertEqual(''.join(outgoing['segments']),original['text']);self.assertTrue(all(len(s['text'])<=512 for s in segments))
  original['content']='。'*201;original['text']=original['name']+chr(10)+original['content'];original['input_binding']=fingerprint({k:v for k,v in original.items() if k!='input_binding'})
  original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items() if k!='input_binding'})
  with self.assertRaisesRegex(PermissionError,'compact segment limit exceeded'):self.adapter.prepare(original)
  for size in (32,2048):
   adapter=CompactSemanticReviewer(supported,reviewer_version='compact-v1',rules_version='rules-v1',segment_chars=size)
   r=request();r['name']='题'*512;r['content']='正文。'*100;r['text']=r['name']+chr(10)+r['content']
   r['candidate_digest']=fingerprint([r['name'],r['content']]);r['input_binding']=fingerprint({k:v for k,v in r.items() if k!='input_binding'})
   _,parts,q=adapter.prepare(r);self.assertEqual(''.join(q['segments']),r['text']);self.assertTrue(all(len(part['text'])<=size for part in parts))
  for size in (True,31,2049,512.0):
   with self.subTest(size=size),self.assertRaises(ValueError):CompactSemanticReviewer(supported,reviewer_version='compact-v1',rules_version='rules-v1',segment_chars=size)

 def test_independent_sentences_are_never_packed_but_all_characters_remain(self):
  original=request();original['name']='部署记录';original['content']='alpha已部署。吞吐量提高37%。'
  original['text']=original['name']+chr(10)+original['content'];original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'})
  _,segments,outgoing=self.adapter.prepare(original)
  self.assertEqual([r['text']for r in segments],['部署记录'+chr(10),'alpha已部署。','吞吐量提高37%。'])
  self.assertEqual(''.join(outgoing['segments']),original['text'])
 async def test_one_unknown_independent_sentence_rejects_complete_decision(self):
  original=request();original['content']='alpha已部署。性能尚无原件。';original['text']=original['name']+chr(10)+original['content'];original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'})
  async def model(q):
   result=await supported(q);result['segments'][-1].update(verdict='unknown',evidence=[]);return result
  with self.assertRaises(PermissionError):await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(original)
 def test_decimal_build_identifiers_and_same_sentence_conjunction_are_preserved(self):
  original=request();original['content']='alpha build-1.2已部署且吞吐量增加37.5%。';original['text']=original['name']+chr(10)+original['content'];original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'})
  _,segments,outgoing=self.adapter.prepare(original)
  self.assertEqual(len(segments),2);self.assertEqual(segments[-1]['text'],original['content'])
  self.assertEqual(''.join(outgoing['segments']),original['text'])

 def test_semicolons_numeric_english_sentence_end_and_trailing_newline_keep_boundaries(self):
  original=request();original['content']='Build 7. Throughput improved;第三句；第四句。'+chr(10)
  original['text']=original['name']+chr(10)+original['content'];original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'})
  _,parts,q=self.adapter.prepare(original)
  self.assertEqual(q['segments'][1:],['Build 7.',' Throughput improved;','第三句；','第四句。'+chr(10)])
  self.assertEqual(''.join(q['segments']),original['text']);self.assertTrue(all(len(row['text'])<=512 for row in parts))

 async def test_two_fresh_passes_use_complete_same_data_without_first_decision(self):
  seen=[]
  async def model(q):
   seen.append(deepcopy(q));return await supported(q)
  original=request();response=await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(original)
  self.assertEqual(len(seen),2);self.assertNotIn('review_pass',seen[0]);self.assertEqual(seen[1]['review_pass'],'independent_verification')
  self.assertTrue(all(seen[0][key]==seen[1][key]for key in('candidate','segments','evidence','context','input_binding','reviewer_version','rules_version','response_schema')))
  self.assertEqual(set(seen[1])-set(seen[0]),{'review_pass'});self.assertIn('every individual factual assertion',seen[1]['instructions'])
  self.assertNotIn('prior_decision',seen[1]);self.assertNotIn('first_response',seen[1])
  self.assertEqual(''.join(row['text']for row in response['segments']),original['text'])
 async def test_first_unknown_or_invalid_never_calls_second_pass(self):
  for mode in ('unknown','invalid'):
   calls=[]
   async def model(q):
    calls.append(deepcopy(q));result=await supported(q)
    if mode=='unknown':result['segments'][-1]['verdict']='unknown'
    else:result['segments'][-1]['evidence']=[True]
    return result
   with self.subTest(mode=mode),self.assertRaises(PermissionError):await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
   self.assertEqual(len(calls),1)
 async def test_second_unknown_invalid_mutation_and_callback_replacement_reject(self):
  for mode in ('unknown','invalid','request','callback','version'):
   calls=[];original=request();adapter=None
   async def model(q):
    calls.append(deepcopy(q));result=await supported(q)
    if len(calls)==2:
     if mode=='unknown':result['segments'][-1]['verdict']='unknown'
     elif mode=='invalid':result['segments'][-1]['evidence']=[True]
     elif mode=='request':q['evidence'][0]['version']='r999'
     elif mode=='callback':adapter._model=supported
     else:adapter.rules_version='other'
    return result
   adapter=CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')
   with self.subTest(mode=mode),self.assertRaises(PermissionError):await adapter(original)
   self.assertEqual(len(calls),2)
 async def test_two_pass_valid_multi_original_evidence_preserves_each_exact_span(self):
  original=request();extra=deepcopy(original['evidence'][0]);extra['source']='original-2';extra['text']='alpha另一份同范围运行原件';extra['document']='other-document';extra['fact']='fact-2';original['evidence'].append(extra)
  original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'})
  calls=[]
  async def model(q):calls.append(deepcopy(q));return dict(segments=[dict(verdict='supported',category='deployment',evidence=[0,1])for _ in q['segments']])
  response=await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(original)
  self.assertEqual(len(calls),2)
  self.assertTrue(all([e['source']for e in row['evidence']]==['original-1','original-2']for row in response['segments']))

 async def test_nonempty_title_citation_rule_is_explicit_in_both_fresh_passes(self):
  seen=[]
  async def model(q):seen.append(deepcopy(q));return await supported(q)
  await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
  self.assertEqual(len(seen),2)
  for outgoing in seen:
   self.assertIn('Every supported segment must cite one or more distinct original indices',outgoing['instructions'])
   self.assertIn('actually support that entire segment in the selected category',outgoing['instructions'])
   self.assertIn('also applies to neutral headings and titles',outgoing['instructions'])
   self.assertIn('return unknown instead of supported with an empty list',outgoing['instructions'])
   self.assertIn('Do not guess or borrow citations',outgoing['instructions'])
  self.assertNotIn('prior_decision',seen[1]);self.assertNotIn('first_response',seen[1])

 async def test_first_pass_empty_title_reference_is_refused_without_second_call(self):
  calls=[];returned=[]
  async def model(q):
   calls.append(deepcopy(q));result=await supported(q);result['segments'][0]['evidence']=[];returned.append(deepcopy(result));return result
  with self.assertRaisesRegex(PermissionError,'invalid compact source index'):
   await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(request())
  self.assertEqual(len(calls),1);self.assertEqual(returned[0]['segments'][0]['evidence'],[])

 async def test_second_pass_empty_title_reference_is_refused_without_repair_or_retry(self):
  calls=[];returned=[];original=request();saved=deepcopy(original)
  async def model(q):
   calls.append(deepcopy(q));result=await supported(q)
   if len(calls)==2:result['segments'][0]['evidence']=[]
   returned.append(result);return result
  with self.assertRaisesRegex(PermissionError,'invalid compact source index'):
   await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(original)
  self.assertEqual(len(calls),2);self.assertEqual(original,saved)
  self.assertEqual(returned[0]['segments'][0]['evidence'],[0]);self.assertEqual(returned[1]['segments'][0]['evidence'],[])

 async def test_joint_environment_heading_keeps_nonempty_multi_source_references(self):
  original=request();original['name']='alpha部署状态';original['content']='alpha的build-1已在staging部署，alpha的build-2已在production部署。'
  first=original['evidence'][0];first['text']='alpha / deployment / staging / build-1 = 已部署';first['claim'].update(environment='staging',build='build-1')
  extra=deepcopy(first);extra.update(source='original-2',document='other-document',fact='fact-2',text='alpha / deployment / production / build-2 = 已部署');extra['claim'].update(environment='production',build='build-2');original['evidence'].append(extra)
  original['text']=original['name']+chr(10)+original['content'];original['candidate_digest']=fingerprint([original['name'],original['content']]);original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'})
  calls=[]
  async def model(q):calls.append(deepcopy(q));return dict(segments=[dict(verdict='supported',category='deployment',evidence=[0,1])for _ in q['segments']])
  decision=await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(original)
  host=SemanticPageHost.__new__(SemanticPageHost);host.reviewer_version='compact-v1';host.rules_version='rules-v1'
  self.assertEqual(len(host.validate_review(original,decision)),64);self.assertEqual(len(calls),2)
  self.assertEqual(''.join(row['text']for row in decision['segments']),original['text'])
  for row in decision['segments']:self.assertEqual([ref['source']for ref in row['evidence']],['original-1','original-2'])

 async def test_unknown_quantitative_assertion_remains_rejected_with_valid_title_reference(self):
  for text in ('alpha已部署且吞吐量提高37%。','alpha is deployed and throughput improved by 37%.'):
   original=request();original['content']=text;original['text']=original['name']+chr(10)+text;original['candidate_digest']=fingerprint([original['name'],text]);original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'});calls=[]
   async def model(q):
    calls.append(deepcopy(q));result=await supported(q)
    if len(calls)==2:result['segments'][-1]['verdict']='unknown'
    return result
   with self.subTest(text=text),self.assertRaisesRegex(PermissionError,'compact statement unknown or contradicted'):
    await CompactSemanticReviewer(model,reviewer_version='compact-v1',rules_version='rules-v1')(original)
   self.assertEqual(len(calls),2)

 async def test_citation_revision_keeps_explicit_reviewer_and_rules_versions_bound(self):
  original=request();original.update(reviewer_version='compact-dual-citation-v6',rules_version='semantic-dual-citation-rules-v6');original['input_binding']=fingerprint({k:v for k,v in original.items()if k!='input_binding'});calls=[]
  async def model(q):calls.append(deepcopy(q));return await supported(q)
  adapter=CompactSemanticReviewer(model,reviewer_version='compact-dual-citation-v6',rules_version='semantic-dual-citation-rules-v6')
  decision=await adapter(original);self.assertEqual(len(calls),2)
  self.assertEqual((decision['reviewer_version'],decision['rules_version']),('compact-dual-citation-v6','semantic-dual-citation-rules-v6'))
  for field,old in [('reviewer_version','compact-dual-review-v5'),('rules_version','semantic-dual-rules-v5')]:
   changed=deepcopy(original);changed[field]=old;changed['input_binding']=fingerprint({k:v for k,v in changed.items()if k!='input_binding'})
   with self.subTest(field=field),self.assertRaisesRegex(PermissionError,'compact reviewer version changed'):await adapter(changed)
  self.assertEqual(len(calls),2)

if __name__=='__main__':unittest.main(verbosity=2)
