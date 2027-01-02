"""Explicit DSH worker composition. Importing performs no I/O or startup.

An independently selected startup file owns engine construction and credentials.
The fixed manifest is trusted host input, never inferred from extracted prose.
This factory installs nothing and supplies no model or authorization service.
"""


async def create_worker(runtime):
    import asyncio
    import importlib.util
    import json
    from pathlib import Path
    from uuid import uuid4,UUID
    from . import Claim, Ledger, Scope
    from .hindsight import HindsightSources, SourceSpec
    from .dsh_storage import DshHostStorage
    from .dsh_reads import DshHostReads
    from .host_reader import VerifiedHostReader
    from .ledger import fingerprint
    # The worker deliberately executes under this canonical module name.
    from memory_guard_worker import WorkerBindings

    def need(ok, message):
        if not ok:
            raise ValueError(message)

    def file(value):
        path = Path(value)
        need(path.is_absolute() and path.resolve(strict=True).is_file(), 'explicit startup file required')
        return path.resolve(strict=True)

    def unique(pairs):
        result = {}
        for key,value in pairs:
            need(key not in result, 'duplicate startup manifest field')
            result[key] = value
        return result

    options = json.loads(json.dumps(runtime.options,allow_nan=False))
    required = {'root', 'gateway_home', 'manifest', 'engine_factory', 'engine_options'}
    review_options = {'source_review_factory','source_review_options'}
    progress_options = {'progress_binding'}
    need(type(options) is dict and (set(options) in (required, required | review_options, required | progress_options, required | review_options | progress_options)),
         'fixed factory options required')
    progress_binding = options.get('progress_binding')
    if progress_binding is not None:
        from .ledger import identifier
        need(type(progress_binding) is dict and set(progress_binding) == {'event_id','query','branch'},
             'fixed progress binding required')
        identifier(progress_binding['event_id'])
        identifier(progress_binding['query'])
        need(len(progress_binding['query']) <= 256 and type(progress_binding['branch']) is str,
             'bounded progress query and branch required')
        if progress_binding['branch']: identifier(progress_binding['branch'])
    binding = dict(runtime.binding)
    need(set(binding) == {'client','project','bank','scope_identity'} and binding['client'] == 'dsh', 'DSH binding required')
    manifest_path, engine_path = file(options['manifest']), file(options['engine_factory'])
    review_path = file(options['source_review_factory']) if 'source_review_factory' in options else None
    review_digest = fingerprint(review_path.read_text(encoding='utf8')) if review_path else None
    raw = manifest_path.read_bytes()
    need(len(raw) <= 1048576, 'bounded startup manifest required')
    manifest = json.loads(raw,object_pairs_hook=unique)
    need(type(manifest) is dict and set(manifest) == {'format','binding','mappings'} and
         manifest['format'] == 'trusted-dsh-source-manifest-v1' and manifest['binding'] == binding,
         'manifest scope mismatch')
    rows = manifest['mappings']
    fields = {'event_id','original','revision','claim','value','fact_text','action','expected'}
    need(type(rows) is list and 0 < len(rows) <= 100 and all(type(row) is dict and set(row) == fields for row in rows),
         'explicit reviewed mappings required')
    scope = Scope('dsh', binding['project'])
    # Validate the entire manifest before creating a directory or an engine.
    for row in rows:
        from .ledger import identifier
        identifier(row['event_id'])
        need(row['action'] in ('fact','correct','change') and type(row['expected']) is int and row['expected'] >= 0,
             'invalid reviewed revision')
        need(row['fact_text'] or review_path is not None, 'automatic mapping requires an explicit reviewer')
        SourceSpec(scope,binding['bank'],Claim(**row['claim']),row['value'],'validation',row['revision'],str(uuid4()),
                   fragment=row['original'],fact_text=row['fact_text'])
    need(len({row['event_id'] for row in rows}) == len(rows) and
         len({(row['original'],row['revision']) for row in rows}) == len(rows), 'ambiguous manifest')
    root, home = (Path(options[key]).resolve(strict=True) for key in ('root','gateway_home'))
    need(all(Path(options[key]).is_absolute() for key in ('root','gateway_home')) and root.is_dir() and home.is_dir(),
         'explicit isolated directories required')
    need(runtime.permissions.active is True, 'parent permission unavailable')
    engine_digest = fingerprint(engine_path.read_text(encoding='utf8'))
    identity = dict(binding=binding,manifest_digest=fingerprint(manifest),engine_factory=str(engine_path),
                    engine_factory_digest=engine_digest,engine_options_digest=fingerprint(options['engine_options']))
    if review_path:
        identity.update(source_review_factory=str(review_path),source_review_digest=review_digest,
            source_review_options_digest=fingerprint(options['source_review_options']))
    if progress_binding is not None: identity['progress_binding'] = progress_binding
    pin = root/'factory-binding.json'
    if pin.exists():
        need(json.loads(pin.read_bytes()) == identity, 'restart binding changed')
    else:
        with pin.open('x',encoding='utf8') as stream:
            json.dump(identity,stream,ensure_ascii=False)
    ledger = Ledger(root/'guard',scope,create=True)
    spec = importlib.util.spec_from_file_location('_owned_dsh_engine_factory',engine_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = await module.create_engine(options['engine_options'])
    reviewer = None
    try:
        from hindsight_api.models import RequestContext
        sources = HindsightSources(engine,RequestContext(internal=True),scope,binding['bank'])
        storage = DshHostStorage(ledger,sources,bank_id=binding['bank'],scope_identity=binding['scope_identity'],
                                 is_authorized=lambda admission: current() and runtime.permissions.admission_current(admission))
        sync_lock = asyncio.Lock()
        inventory = ()
        audit = []
        closed = False

        def current():
            return (not closed and runtime.permissions.active is True and manifest_path.read_bytes() == raw
                    and fingerprint(engine_path.read_text(encoding='utf8')) == engine_digest
                    and (review_path is None or fingerprint(review_path.read_text(encoding='utf8')) == review_digest))

        reviewer = None
        cache = {}
        review_counts = dict(attempts=0,cache_hits=0)
        if review_path:
            from .source_review import SourceMappingReviewer
            review_module = importlib.util.spec_from_file_location('_owned_source_review_factory',review_path)
            owned_review = importlib.util.module_from_spec(review_module)
            review_module.loader.exec_module(owned_review)
            reviewer = await owned_review.create_reviewer(sources,options['source_review_options'],is_authorized=current)
            need(type(reviewer) is SourceMappingReviewer and reviewer.sources is sources,
                 'expected the same fixed source reviewer')

        def read_current():
            from .original_outbox import _permitted
            if not current():
                return False
            if reviewer is not None:
                reviewer._pins()
                if not _permitted(reviewer.is_authorized):
                    return False
                reviewer._pins()
            return current()

        async def mapping(candidate,turn,recheck):
            from .original_outbox import _permitted
            denied = False
            def allowed():
                nonlocal denied
                reviewer._pins()
                valid = (not denied and current() and recheck() is True and
                    _permitted(reviewer.is_authorized) and
                    storage.outbox._allowed(turn,lambda: current() and recheck() is True))
                denied = not valid
                return valid
            need(allowed(), 'source mapping permission changed')
            reviewer._pins()
            async def snapshot():
                document = await engine.get_document(candidate.document_id,binding['bank'],request_context=sources.request)
                need(allowed(), 'source mapping revoked during original read')
                document = json.loads(json.dumps(document,allow_nan=False))
                unit = await engine.get_memory_unit(binding['bank'],candidate.fact_id,request_context=sources.request)
                need(allowed(), 'source mapping revoked during fact read')
                return json.loads(json.dumps(dict(document=document,unit=unit),allow_nan=False))
            before = await snapshot()
            key = fingerprint([candidate.source,candidate.fact_id,before,reviewer.reviewer_version,reviewer.rules_version])
            if key in cache:
                cached = cache[key]
                resolved = await sources.resolve(cached)
                need(allowed(), 'source mapping revoked after resolve')
                after = await snapshot()
                reviewer._pins()
                if resolved.get('status') == 'verified' and resolved.get('fact_id') == cached.fact_id and before == after:
                    review_counts['cache_hits'] += 1
                    return cached,resolved
                cache.pop(key,None)
                return None
            # No persistent approval. A restarted worker always invokes the reviewer again.
            review_counts['attempts'] += 1
            result = await reviewer.review(candidate,candidate.fact_text,recheck=allowed)
            need(allowed(), 'source mapping revoked during review')
            reviewer._pins()
            if result.get('status') != 'verified':
                return None
            after = await snapshot()
            if before != after:
                return None
            mapped,resolved = result['spec'],result['resolved']
            cache.clear() if len(cache) >= 100 else None
            cache[key] = mapped
            return mapped,resolved

        async def document_units(document,recheck):
            result = await engine.list_memory_units(binding['bank'],fact_type='world',state='valid',
                document_id=document,limit=100,offset=0,request_context=sources.request)
            need(current() and recheck() is True, 'factory revoked during source lookup')
            # Preserve the whole returned inventory before the next engine await.
            result = json.loads(json.dumps(result,allow_nan=False))
            need(type(result) is dict and type(result.get('total')) is int and 0 <= result['total'] <= 100
                and result.get('offset') == 0 and type(result.get('items')) is list
                and len(result['items']) == result['total'], 'incomplete source inventory')
            ids = []
            for item in result['items']:
                need(type(item) is dict and item.get('document_id') == document, 'source document attribution mismatch')
                uid = item.get('id')
                need(type(uid) is str and str(UUID(uid)) == uid, 'invalid source inventory identity')
                ids.append(uid)
            need(len(ids) == len(set(ids)), 'duplicate source inventory identity')
            return result

        async def refresh(recheck):
            nonlocal inventory
            async with sync_lock:
                need(current() and recheck() is True, 'factory permission changed')
                accepted = []
                for row in rows:
                    # Only this factory's protected, successfully delivered owner originals.
                    # A matching string elsewhere in the bank never grants source ownership.
                    with storage.outbox._db() as db:
                        originals = db.execute("SELECT sequence,ref,digest,payload,state FROM originals WHERE state='stored'").fetchall()
                    need(len(originals) <= 100, 'bounded owned source inventory exceeded')
                    verified = []
                    scanned_documents = []
                    for stored in originals:
                        turn = storage.outbox._decode(stored,None)
                        if (turn is None or turn.text != row['original'] or turn.version != row['revision'] or
                                not storage.outbox._allowed(turn,lambda:current() and recheck() is True)):
                            continue
                        document = 'turn-' + stored[1]
                        result = await document_units(document,recheck)
                        scanned_documents.append((document,result))
                        for item in result['items']:
                            if row['fact_text'] and item.get('text') != row['fact_text']:
                                continue
                            need(item.get('document_id') == document, 'source document attribution mismatch')
                            try:
                                candidate = SourceSpec(scope,binding['bank'],Claim(**row['claim']),row['value'],
                                    document,row['revision'],item['id'],fragment=row['original'],fact_text=item['text'])
                            except ValueError:
                                if row['fact_text']:
                                    raise
                                # An unrelated whole extraction cannot map this fixed claim.
                                # Continue enumerating the other complete facts in the same document.
                                continue
                            if row['fact_text']:
                                checked = await sources.resolve(candidate)
                            else:
                                mapped = await mapping(candidate,turn,recheck)
                                if mapped is None:
                                    continue
                                candidate,checked = mapped
                            need(current() and recheck() is True, 'factory revoked during source resolve')
                            if checked['status'] == 'verified' and storage.outbox._allowed(turn,lambda:current() and recheck() is True):
                                verified.append((candidate,checked,turn,stored[1]))
                    # Recheck every scanned document after all candidate/model awaits.
                    # Changes observed in another document also invalidate this decision.
                    for document,before_units in scanned_documents:
                        after_units = await document_units(document,recheck)
                        need(before_units == after_units, 'source inventory changed during mapping')
                    with storage.outbox._db() as db:
                        latest_originals = db.execute("SELECT sequence,ref,digest,payload,state FROM originals WHERE state='stored'").fetchall()
                    need(originals == latest_originals, 'owned original inventory changed during mapping')
                    if len(verified) > 1:
                        raise ValueError('ambiguous reviewed source')
                    if not verified:
                        continue
                    candidate,checked,turn,turn_ref = verified[0]
                    # A prior event is idempotently rechecked by Ledger.record on restart.
                    need(storage.outbox._allowed(turn,lambda:current() and recheck() is True), 'original excluded before mapping commit')
                    ledger.record(event_id=row['event_id'],action=row['action'],expected=row['expected'],turn_ref=turn_ref,**checked['record'])
                    accepted.append(candidate)
                inventory = tuple(accepted)
                audit.append(dict(sources=[s.source for s in inventory],revision=ledger.revision))
                del audit[:-32]

        original_dispatch = storage.dispatch
        async def dispatch(operation,payload,*,recheck):
            result = await original_dispatch(operation,payload,recheck=recheck)
            if operation == 'observe' and result.get('stored') is True:
                await refresh(recheck)
            return result
        storage.dispatch = dispatch

        def correction_lookup(query):
            if progress_binding is None or query != progress_binding['query']:
                return None
            from .host_reader import CorrectionProgressRequest
            return CorrectionProgressRequest(scope=scope,event_id=progress_binding['event_id'],branch=progress_binding['branch'])

        async def prepare_query(query,*,recheck):
            need(read_current() and recheck() is True, 'factory progress permission changed')
            if progress_binding is not None and query == progress_binding['query']:
                return
            await refresh(recheck)

        def create_reads(channel):
            branch = progress_binding['branch'] if progress_binding is not None else ''
            return DshHostReads(ledger,sources,home=home,branch=branch,
                is_authorized=lambda: read_current() and runtime.permissions.read_current(),
                **({'prepare_context':lambda *,recheck: refresh(recheck)} if progress_binding is None else
                   {'prepare_query_context':prepare_query}),
                reader_factory=lambda: VerifiedHostReader(ledger,sources,inventory,branch=branch,
                    correction_lookup=correction_lookup))

        async def close():
            nonlocal closed
            closed = True
            cache.clear()
            if reviewer is not None: reviewer.close()
            await engine.close()
            with (root/'factory-close.json').open('w',encoding='utf8') as stream:
                json.dump(dict(closed=True,binding=binding,manifest_digest=fingerprint(manifest),
                    revision=ledger.revision,sources=[s.source for s in inventory],source_reads=audit,
                    tested_factory=True,production_installed=False,source_review=review_counts),stream,ensure_ascii=False)

        need(current(), 'parent disconnected during factory startup')
        return WorkerBindings(storage,create_reads=create_reads,close=close)
    except BaseException:
        from .source_review import SourceMappingReviewer
        if type(reviewer) is SourceMappingReviewer: reviewer.close()
        await engine.close()
        raise
