"""Build additive full/incremental scan support for either isolated backend."""
import argparse
import ast
from pathlib import Path

ROOT=Path(__file__).resolve().parent
MARKER='# Personal preference full scan support v1'


def once(text,old,new):
    if text.count(old)!=1:
        raise ValueError('Unsupported preference scan integration')
    return text.replace(old,new)


def render_facts(source):
    text=source.decode('utf8').replace('\r\n','\n')
    if MARKER in text:
        return source
    text=once(text,'def ensure(db):\n',
        "def ensure(db):\n    db.execute('''CREATE TABLE IF NOT EXISTS fact_full_windows (\n"
        "        bank TEXT PRIMARY KEY,watermark REAL,start REAL,end REAL,offset INTEGER,\n"
        "        full INTEGER,audit REAL,last_poll REAL)''')\n")
    text=once(text,'def _ingest(bank, name, row, registry, generation):',
              'def _ingest(bank, name, row, registry, generation, *, historical=False):')
    text=once(text,"            if not (previous and previous['status']=='cancelled' and previous['reason']=='paused'):",
              "            if not ((historical and not old['job']) or (previous and previous['status']=='cancelled' and previous['reason']=='paused')):")
    if "fresh=not baseline or" in text:
        text=once(text,"fresh=not baseline or _time(row.get('updated_at'))>=float(baseline[0])",
                  "fresh=historical or not baseline or _time(row.get('updated_at'))>=float(baseline[0])")
    text=once(text,'pages_per_bank=2, force=False, poll=False):',
              'pages_per_bank=2, force=False, poll=False, historical=False):')
    begin=text.index('def scan_once(')
    end=text.index('\n\ndef source(',begin)
    scan=text[begin:end]
    scan=once(scan,'    fetch = fetch or request',
              "    windows='fact_full_windows' if historical else 'fact_windows'\n    fetch = fetch or request")
    # Table names are fixed local enums. Values continue to use SQL parameters.
    lines=scan.splitlines(keepends=True)
    for i,line in enumerate(lines):
        if 'fact_windows' in line and ('db.execute(' in line or 'WHERE bank=?' in line):
            line=line.replace('fact_windows','{windows}')
            line=line.replace("db.execute('","db.execute(f'")
            lines[i]=line
    scan=''.join(lines)
    scan=once(scan,"                if window and not window['end'] and not force and not poll and now-window['last_poll'] < 60:",
              "                if historical and window and not window['end']:\n                    continue\n"
              "                if window and not window['end'] and not force and not poll and now-window['last_poll'] < 60:")
    scan=once(scan,'full = int(force or now-audit >= 3600)',
              'full = int(historical or force or now-audit >= 3600)')
    scan=once(scan,"counts['queued'] += _ingest(bid,bank.get('name',bid),row,registry,window['end'])",
              "counts['queued'] += (_ingest(bid,bank.get('name',bid),row,registry,window['end'],historical=True)\n"
              "                                         if historical else _ingest(bid,bank.get('name',bid),row,registry,window['end']))")
    text=MARKER+'\n'+text[:begin]+scan+text[end:]
    ast.parse(text)
    return text.encode('utf8')


def plan(folder):
    folder=folder.resolve(strict=True)
    if folder.name not in ('personal_prefs','dsh_prefs'):
        raise ValueError('Expected one explicit preference backend directory')
    changes={}
    for name in ('facts.py','manual.py'):
        path=folder/name
        if path.resolve()!=path or not path.is_file():
            raise ValueError('Invalid backend source path')
        before=path.read_bytes()
        after=render_facts(before) if name=='facts.py' else (ROOT/'dsh_prefs/manual.py').read_bytes()
        ast.parse(after)
        if before!=after:
            changes[path]=(before,after)
    return changes


def install(changes,backup):
    backup.mkdir(parents=True,exist_ok=False)
    done=[]
    try:
        for path,(before,after) in changes.items():
            if path.read_bytes()!=before:
                raise ValueError('Concurrent backend source change')
            (backup/path.name).write_bytes(before)
            temporary=path.with_suffix('.extract-mode.tmp')
            temporary.write_bytes(after)
            temporary.replace(path)
            done.append(path)
    except Exception:
        for path in reversed(done):
            if path.read_bytes()==changes[path][1]:
                path.write_bytes(changes[path][0])
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend',type=Path,required=True)
    parser.add_argument('--backup',type=Path)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    edits=plan(args.backend)
    print('Backend source files to update',len(edits))
    if args.apply and edits:
        if not args.backup:
            parser.error('--backup is required with --apply')
        install(edits,args.backup)
