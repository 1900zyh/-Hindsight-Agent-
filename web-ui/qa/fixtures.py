"""Fictional, in-memory responses for the isolated control plane preview."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, unquote


_NOW = datetime.now(timezone.utc).replace(microsecond=0)
_PROJECTS = [
    ('demo', '星图 · 产品设计', 1284, 6),
    ('research', '用户研究与访谈', 862, 95),
    ('design-system', '设计系统', 536, 245),
    ('engineering', '工程实践', 407, 1490),
    ('releases', '版本发布记录', 263, 3120),
    ('ideas', '灵感收集', 98, 5220),
    ('archive', '归档资料', 0, 0),
]
_NOTES = [
    ('首页导航方案', '新版导航集中展示最近打开的项目，支持按名称筛选。'),
    ('访谈纪要', '参与体验的设计师希望在列表页直接查看最近更新时间。'),
    ('搜索体验', '搜索结果优先展示标题匹配的项目，再按相关性排序。'),
    ('界面规范', '主按钮用于页面最重要的操作，次要动作使用描边按钮。'),
    ('移动端适配', '在窄屏设备上，详情面板从底部展开。'),
    ('发布计划', '产品团队将在下一次评审前完成深色模式的验收。'),
]


def _ago(minutes):
    return (_NOW - timedelta(minutes=minutes)).isoformat()


def sample(path, query):
    """Return JSON-compatible demo data or None for an unhandled request."""
    params = dict(parse_qsl(query))
    parts = unquote(path).strip('/').split('/')
    if len(parts) < 2 or parts[0] != 'api':
        return None
    resource = parts[1]
    bank = parts[2] if len(parts) > 2 else params.get('bank_id', 'demo')
    sub = '/'.join(parts[3:])
    keyword = params.get('q', '').casefold()
    offset = int(params.get('offset', 0))
    limit = int(params.get('limit', 50))

    def page(items, key='items'):
        return {key: items[offset:offset + limit], 'total': len(items),
                'limit': limit, 'offset': offset}

    if path == '/api/version':
        return dict(api_version='1.4.1', features=dict(
            observations=True, worker=True, bank_config_api=True, file_upload_api=True,
            document_export_api=True, document_import_api=True, knowledge_banks=True,
            store_document_text=True, sessions=True))
    if path == '/api/banks':
        return page([dict(bank_id=uid, name=title, fact_count=count, matched_aliases=[],
                          mission='记录星图产品的设计决策与验证结果。',
                          created_at=_ago((98 - i * 11) * 1440), updated_at=_ago(age),
                          last_document_at=_ago(age) if count else None,
                          last_write_at=_ago(age) if count else None)
                     for i, (uid, title, count, age) in enumerate(_PROJECTS)
                     if keyword in (title + uid).casefold()], 'banks')
    if resource == 'knowledge-banks' and not sub:
        libraries = [dict(bank_id=uid, name=title, document_count=n, passage_count=n * 16,
                          pending_count=0, failed_count=0, documents_by_media_type={'text': n},
                          created_at=_ago(48000 + i * 1600), updated_at=_ago(55 + i * 300),
                          last_document_at=_ago(55 + i * 300))
                     for i, (uid, title, n) in enumerate([
                         ('guide', '产品手册', 48), ('specs', '设计规范', 32),
                         ('support', '常见问题', 16)]) if keyword in (uid + title).casefold()]
        if len(parts) == 2:
            return page(libraries, 'banks')
        return next((x for x in libraries if x['bank_id'] == bank), None)
    if resource == 'stats' and not sub:
        return dict(bank_id=bank, total_nodes=1284, total_documents=126, total_links=4310,
                    nodes_by_fact_type=dict(world=791, experience=349, observation=144),
                    links_by_link_type=dict(semantic=1850, temporal=1050, entity=1410),
                    total_observations=144, pending_consolidation=0, failed_consolidation=0,
                    last_consolidated_at=_ago(6), operations_by_status=dict(completed=178))
    if (resource, sub) in [('stats', 'memories-timeseries'), ('knowledge-banks', 'stats/timeseries')]:
        period = params.get('period', '7d')
        count = {'1d': 24, '7d': 7, '30d': 30, '90d': 90}.get(period, 7)
        step = 60 if period == '1d' else 1440
        return dict(trunc='hour' if period == '1d' else 'day', buckets=[
            dict(time=_ago(step * (count - i - 1)), world=[14, 25, 19, 38, 26, 35, 24][i % 7],
                 experience=4 + i * 3 % 11, observation=2 + i * 2 % 5,
                 documents=1 + i * 4 % 8, passages=10 + i * 5 % 30) for i in range(count)])
    if resource == 'operations' or (resource == 'knowledge-banks' and sub == 'operations'):
        kinds = ('retain', 'consolidation', 'retain', 'retain', 'consolidation', 'retain')
        if resource == 'knowledge-banks':
            kinds = ('knowledge_ingest',) * 3
        return page([dict(operation_id=f'demo-op-{i:04}', operation_type=kind, status='completed',
                          created_at=_ago(11 + i * 47), started_at=_ago(11 + i * 47),
                          completed_at=_ago(10 + i * 47), updated_at=_ago(10 + i * 47),
                          document_id=_NOTES[i][0], items_count=i + 1, result_metadata={})
                     for i, kind in enumerate(kinds) if params.get('type', kind) == kind
                     and params.get('status', 'completed') == 'completed'], 'operations')
    if resource == 'documents' or (resource == 'knowledge-banks' and parts[3:4] == ['documents']):
        docs = [dict(id=title, document_id=title, filename=title + '.md', text=body,
                     original_text=body, content=body, content_type='text/markdown',
                     size_bytes=1830 + i * 300, tags=['星图'], metadata={}, status='ready',
                     text_length=len(body), document_metadata={}, event_date=_ago(150 + i * 390),
                     media_type='text', passage_count=8 + i, memory_unit_count=5 + i,
                     created_at=_ago(150 + i * 390), updated_at=_ago(6 + i * 390))
                for i, (title, body) in enumerate(_NOTES) if keyword in title + body]
        if resource == 'knowledge-banks':
            for doc in docs:
                uid = quote(doc['document_id'])
                doc['document_url'] = f'/v1/default/knowledge-banks/{quote(bank)}/documents/{uid}/file'
            if len(parts) >= 5:
                doc = next((d for d in docs if d['document_id'] == parts[4]), None)
                if not doc or len(parts) > 6:
                    return None
                if len(parts) == 6:
                    return doc['text'] if parts[5] == 'file' else None
                doc['passages'] = [dict(index=i, text=doc['text'], media_type='text')
                                   for i in range(doc['passage_count'])]
                return doc
        if 'document_id' in params:
            return next((x for x in docs if x['id'] == params['document_id']), None)
        return {**page(docs, 'documents'), **page(docs)}
    if resource in ('graph', 'list', 'memories'):
        colors = {'world': '#8b5cf6', 'experience': '#ec4899', 'observation': '#6366f1'}
        rows = [dict(id=f'demo-note-{i}', text=body, context=title, document_id=title,
                     fact_type=params.get('type', list(colors)[i % 3]), tags=['星图', '产品'],
                     entities='星图, 产品团队', created_at=_ago(6 + i * 390),
                     occurred_start=_ago(12 + i * 390), occurred_end=_ago(6 + i * 390),
                     mentioned_at=_ago(6 + i * 390), proof_count=2, metadata={})
                for i, (title, body) in enumerate(_NOTES) if keyword in title + body]
        if resource == 'list':
            return page([] if params.get('state') == 'invalidated' else rows)
        if resource == 'memories':
            return next((x for x in rows if x['id'] == bank), None)
        return dict(table_rows=rows, total_units=len(rows),
                    nodes=[dict(data=dict(id=r['id'], label=r['context'], type=r['fact_type'],
                                         color=colors.get(r['fact_type'], '#397eab'))) for r in rows],
                    edges=[dict(data=dict(source=a['id'], target=b['id'], linkType='semantic',
                                          weight=0.8)) for a, b in zip(rows, rows[1:])])
    if resource == 'pages':
        pages = [dict(id=f'page-{i}', kind='page', name=title, parent_id=None, children=[],
                      tags=[], content=body, text=body, timestamp=_ago(68 + i * 630),
                      managed=False, is_stale=False, trigger=None, description=body)
                 for i, (title, body) in enumerate(_NOTES[:3])]
        if bank == 'tree':
            return {'roots': pages}
        if bank == 'search':
            return {'results': [p for p in pages if keyword in p['name']]}
        return next((p for p in pages if p['id'] == bank), None)
    if path == '/api/observations/tree':
        return {'roots': []}
    if path in ('/api/entities', '/api/entities/graph'):
        return dict(items=[], entities=[], nodes=[], edges=[], total=0)
    if resource in ('banks', 'knowledge-banks'):
        if sub == 'config':
            return dict(bank_id=bank, config={}, overrides={}, defaults={})
        if sub == 'sessions/activity':
            return dict(turns=[], thoughts=[])
        if sub in ('aliases', 'mental-models', 'directives', 'observations', 'observations/scopes',
                   'webhooks', 'sessions', 'tags'):
            return {**page([]), sub.split('/')[-1]: []}
    return None
