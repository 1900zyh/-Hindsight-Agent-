"""Integrate the local model settings runtime without replacing other adapters."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

SOURCE = Path(__file__).resolve().parent.parent


def render_api(text):
    if 'from llm_settings import install as install_model_settings' in text:
        return text
    if '    from llm_settings import install\n    install(entry)' in text:
        return text
    if '    from hindsight_api.main import main' in text:
        text = text.replace('    from hindsight_api.main import main',
            '    import hindsight_api.main as entry\n    main = entry.main')
    anchor = '    main = entry.main'
    if text.count(anchor) != 1:
        raise ValueError('Unsupported API host')
    return text.replace(anchor, '    from llm_settings import install as install_model_settings\n    install_model_settings(entry)\n'+anchor)


def render_preferences(text):
    if "module_path = Path(__file__).resolve().parent.parent / 'manager/llm_settings.py'" in text:
        return text
    source = (SOURCE/'personal_prefs/llm.py').read_text('utf8')
    beginning = 'def _post(payload):\n'
    end = '    request = urllib.request.Request(ENDPOINT,'
    block = source.split(beginning,1)[1].split(end,1)[0]
    if text.count(beginning) != 1 or text.count(end) != 1:
        raise ValueError('Unsupported preference transport')
    return text.replace(beginning, beginning+block)


def render_project(text):
    if '# Explicit model selection bypasses the default failover chain.' in text:
        return text
    anchor = "        use_chain = (operation == 'retain' and project_bank(bank_id)"
    if text.count(anchor) != 1:
        raise ValueError('Unsupported project retain adapter')
    addition = """        # Explicit model selection bypasses the default failover chain.
        from llm_settings import selected
        if operation == 'retain' and bank_id and selected(bank_id, 'retain') is not None:
            return self.original.with_config(config, bank_id=bank_id, operation=operation, metadata=metadata)
"""
    return text.replace(anchor, addition+anchor)


def plan(root):
    edits = {}
    for rel, transform in [('manager/api_host.py',render_api), ('personal_prefs/llm.py',render_preferences),
                            ('manager/project_retain.py',render_project)]:
        path = root/rel
        if not path.exists() and rel.endswith('project_retain.py'):
            continue
        before = path.read_bytes()
        after = transform(before.decode('utf8').replace('\r\n','\n')).encode()
        compile(after, rel, 'exec')
        if before.replace(b'\r\n',b'\n') == after:
            after = before
        if before != after:
            edits[Path(rel)] = (before,after)
    rel = Path('manager/llm_settings.py')
    after = (SOURCE/rel).read_bytes()
    before = (root/rel).read_bytes() if (root/rel).exists() else None
    if before != after:
        edits[rel] = (before,after)
    rel = Path('run/llm-settings.json')
    if (root/rel).exists():
        before = (root/rel).read_bytes()
        if json.loads(before).get('version') == 1:
            spec = importlib.util.spec_from_file_location('_model_settings_upgrade',SOURCE/'manager/llm_settings.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            upgraded = module.load(root)
            upgraded['revision'] = module.uuid.uuid4().hex
            edits[rel] = (before,(json.dumps(upgraded,ensure_ascii=False,indent=2)+'\n').encode())
    return edits


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-root',required=True,type=Path)
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args()
    edits = plan(args.app_root)
    print('Runtime files to update',len(edits))
    if not args.dry_run:
        sys.path.insert(0,str(SOURCE/'web-ui'))
        from refresh_all import save
        for rel,(before,after) in edits.items():
            path=args.app_root/rel
            if (path.read_bytes() if path.exists() else None)!=before:
                raise ValueError('Concurrent runtime change')
            path.parent.mkdir(parents=True,exist_ok=True)
            save(path,after)
        if plan(args.app_root):
            raise ValueError('Runtime verification failed')
