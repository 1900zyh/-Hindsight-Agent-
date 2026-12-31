"""Add isolated Codex and DSH preference pages to the Chinese Hindsight 1.4.1 UI."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import zipfile

PACKAGE = Path('node_modules/@vectorize-io/hindsight-control-plane')
NEXT = PACKAGE / 'standalone/.next'
CHUNKS = NEXT / 'static/chunks'
APP = NEXT / 'server/app'
BUILD = Path('build.json')
# Keep the previous v3 archive intact when upgrading the shared header.
BACKUP = Path('.hindsight-dsh-dashboard-v3.1.zip')
DASHBOARD = '2104qeq0wn4el.js'
PICKER = '3h9dp9ds9c11w.js'
DETAIL = '1bw_5o_4nx688.js'
DETAIL_HASH = '9582d0c992ce18ce17af9c096bd0f22974b01e058b32c079db0d572e1022fefc'
PANEL_HASH = '6471449f29d5f8cdda0a76b799c26c4214cc717f8640f856f5d11baca4866c3b'
V3_PICKER = '14b686b305a7d48f0313e2f680ecbaa1f0a5ee6fe30cf2df1e381a675b054cac'
UPSTREAM = b'https://github.com/vectorize-io/hindsight'
REPOSITORY = b'https://github.com/1900zyh/-Hindsight-Agent-'
HEADER_CHUNKS = (
    NEXT / 'server/chunks/ssr/hindsight-control-plane_src_1ed4vkstwf-qu._.js',
    NEXT / 'server/chunks/ssr/hindsight-control-plane_src_20j66h6eta302._.js',
)
V3_HASHES = {
    DASHBOARD: '6f3fad11e7064152a5895cbd8d122e9b03d4b6ef2fa96d0118afd451e4c591a5',
    PICKER: 'ad8aa16c87037232fb7e256f301dd19301aa1e0d8f74f75484b6825fb7121488',
    DETAIL: 'd003f12729a14bfb92e0e9f7f6087462187f7996ec9e2997ff72fab70f087c3d',
}
# Original and expected patched hashes are independent of the local build.json.
BUNDLES = {
    DASHBOARD: (
        'a48c5c905c7516b6c93b352b1fd0e25351874606ee36ccad5ce9127b3d49d6a1',
        '616041141dc0619a0ceea90e41c2891bbde71df75f1da9ad8f5b1566a44603f6',
        {'.html': 10, '.rsc': 30, '.js': 1},
    ),
    PICKER: (
        '125ace118fd00b9e5ff9f646635b0068195467e4b9c637bc0dae6803d344a331',
        'b533821e7654a83cdfb655eb1608ec578e6ef489c0e4b425117dd5f52a497693',
        {'.html': 20, '.rsc': 60, '.js': 4},
    ),
    DETAIL: (DETAIL_HASH, DETAIL_HASH, {'.js': 1}),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def render(name, source):
    """Alter the local folder helpers only. Keep the existing table and router."""
    if name == DETAIL:
        return source
    text = source.decode('utf-8')
    helpers = Path(__file__).with_name('profiles.js').read_text(encoding='utf-8')

    def replace(old, new, count=1):
        nonlocal text
        if text.count(old) != count:
            raise ValueError(f'前端脚本结构不匹配 {name} {old[:40]}')
        text = text.replace(old, new)

    def section(start, stop, new):
        a = text.index(start)
        b = text.index(stop, a)
        replace(text[a:b], new)

    section('const hsPersonalId =', 'const hsFolderKeys =', helpers.rstrip() + '\n')
    section('  // Codex owns', '  if (/^codex',
            '  const profile = hsById(id);\n  if (profile) return profile.key;\n')
    section("  if (key === 'personal') return", "  return key === 'codex'",
            '  const profile = hsByKey(key);\n  if (profile) return profile.scope;\n')
    section('function hsPersonalTitle()', 'function hsProject(', '')
    replace('if (id === hsPersonalId) return hsPersonalTitle();',
            'const profile = hsById(id);\n  if (profile) return profile.title;', 2)
    replace('const groups = {personal: [],', "const groups = {personal: [], 'personal-dsh': [],")
    replace("if (key === 'personal') key = hsPersonalOwner;", 'key = hsByKey(key)?.owner ?? key;')
    section('function hsPersonalMatches(', 'function hsSelectedLabel(', '')

    if name == DASHBOARD:
        replace('function hsPersonalCard(bank, select) {',
                'function hsPersonalCard(bank, select) {\n  const profile = hsById(bank.bank_id);')
        replace("'data-hs-owner':hsPersonalOwner", "'data-hs-owner':profile.owner")
        replace('hsRemember(hsPersonalOwner)', 'hsRemember(profile.owner)')
        replace('children:hsPersonalTitle()', 'children:profile.title')
        replace("children:hsFolderName('personal')", 'children:profile.scope')
        replace('const personal = groups.personal[0];',
                'const personal = hsProfiles.some(profile => groups[profile.key].length);')
        replace('(key === hsPersonalOwner && personal)', 'hsPersonalBank(groups, key)')
        replace('current === hsPersonalOwner ? personal : null', 'hsPersonalBank(groups, current)')
        replace('row.bank_id !== hsPersonalId', '!hsById(row.bank_id)')
    else:
        replace('ef.trim()===hsPersonalId', 'hsById(ef.trim())', 3)
        replace('hsPersonalTitle()+" · "+hsFolderName("personal")',
                'hsById(ef.trim()).title+" · "+hsById(ef.trim()).scope')
        replace('S===hsPersonalId', 'hsById(S)')
        replace('"data-hs-agent":key==="all"?void 0:key,"data-hs-owner":key==="personal"?hsPersonalOwner:void 0',
                '"data-hs-agent":key==="all"?void 0:hsByKey(key)?"personal":key,"data-hs-owner":hsByKey(key)?.owner')
        replace('key!=="personal"', '!hsByKey(key)', 2)
    return text.encode('utf-8')


_CARD = 'visiblePersonal&&hsPersonalCard(visiblePersonal,B)'
_V2_CARD = ('visiblePersonal&&(desktop&&current==="dsh"?'
            's.jsx(hsDshPanel,{bank:visiblePersonal,select:B}):hsPersonalCard(visiblePersonal,B))')
_V3_CARD = ('visiblePersonal&&(desktop?'
            's.jsx(hsOverview,{bank:visiblePersonal,select:B},visiblePersonal.bank_id):hsPersonalCard(visiblePersonal,B))')
_ICON = 'function hsFolderIcon('


def _replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f'未找到唯一的前端挂载位置 {old[:50]}')
    return text.replace(old, new)


def _helper(file):
    """Reproduce the v3 bootstrap before parity.py and ui_layout.py run.

    The v3 hashes, rollback archive and refresh_all base depend on the original
    bytes. The newer components need HsManualExtract, unavailable at this step.
    ui_layout.py reads the unmodified current sources for the final dashboard.
    """
    text = Path(__file__).with_name(file).read_text(encoding='utf-8').rstrip() + '\n'
    if file == 'panel.js':
        text = _replace(text, 'margin:0 20px; padding:16px 0;', 'margin:0 20px; padding:13px 0;')
        text = _replace(text, 'column-gap:24px; margin-bottom:16px;', 'column-gap:24px; margin-bottom:10px;')
        text = _replace(text, '.hs-dsh-panel .dsh-history { margin-top:13px;gap:10px;font-size:12px; }\n', '')
        text = _replace(text, "'已暂停' : '学习已开启'",
                        "'已暂停' : last?.result === 'error' ? '最近一次失败' : '学习已开启'")
        text = _replace(text, "'历史事件  '", "'最近事件  '")
        start = text.index('      jsx(HsManualExtract,')
        end = text.index("        jsx('span',{className:'dsh-last'", start)
        text = _replace(text, text[start:end], """      s.jsxs('div',{className:'dsh-row',children:[
        data && jsx('span',{className:'dsh-state','data-result':!data.enabled?'skipped':last?.result==='error'?'error':'ok',children:state}),
""")
        text = _replace(text, "      ]}),\n      last && jsx('ol',{id:'hs-'+profile.owner+'-log'", """        jsx('button',{className:'dsh-action',type:'button',onClick:refresh,children:'刷新状态'}),
        last && jsx('button',{className:'dsh-action',type:'button','aria-expanded':expanded,'aria-controls':'hs-dsh-log',
          onClick:()=>toggle(!expanded),children:expanded?'收起记录':'运行记录'})
      ]}),
      last && jsx('ol',{id:'hs-dsh-log'""")
    elif file == 'detail.js':
        text = _replace(text, '.hs-preferences .hp-extraction {margin:0 0 20px;}\n', '')
        start = text.index("draft.localOnly?\n") + len("draft.localOnly?\n")
        end = text.index('\n', start)
        text = _replace(text, text[start:end], "              '本机偏好仍会进入 '+title+' 的模型上下文。已同步的旧副本将被撤下。':")
        text = _replace(text, "        summary && button('toggle',",
                        "        button('refresh',busy==='list'?'刷新中…':'刷新',()=>request({action:'list'}),'','refresh',!!busy),\n"
                        "        summary && button('toggle',")
        start = text.index("    h('div',{className:'hp-extraction'},")
        text = _replace(text, text[start:text.index('    !draft && issue,', start)], '')
    return text


def with_status(dashboard):
    """Reproduce the pinned v2 baseline for the migration smoke test."""
    text = dashboard.decode('utf-8')
    text = _replace(text, _CARD, _V2_CARD)
    return _replace(text, _ICON, _helper('status.js') + _ICON).encode('utf-8')


def _grouped(name, source):
    """Normalize each accepted baseline to its pinned v1 bytes, entirely in memory."""
    original, grouped, _ = BUNDLES[name]
    stamp = digest(source)
    if stamp == original:
        source = render(name, source)
    elif name == DASHBOARD and stamp == PANEL_HASH:
        text = _replace(source.decode('utf-8'), _V2_CARD, _CARD)
        source = _replace(text, _helper('status.js') + _ICON, _ICON).encode('utf-8')
    if digest(source) != grouped:
        raise ValueError(f'分组脚本校验失败 {name}')
    return source


# The detail bundle has its own module scope (t = JSX, s = React). The bank
# provider follows navigation in an effect. Never mount the previous bank's
# manager while waiting for that state to catch up with the URL, or vice versa.
_DETAIL_HELPERS = """
function hsPreferenceId(id) {
  return id === 'personal-preferences' || id === 'personal-preferences-dsh';
}
function hsPreferenceWatch(notify) {
  const media = window.matchMedia('(min-width: 960px)');
  media.addEventListener('change', notify);
  return () => media.removeEventListener('change', notify);
}
function hsPreferenceDesktop() {
  return window.matchMedia('(min-width: 960px)').matches;
}
"""
_HOME = '"home"===y&&g&&(0,t.jsx)(tC,{bankId:g,onNavigate:e=>e$(e)})'
_V3_HOME = ('"home"===y&&g&&(hsManage?t.jsx(HsPreferences,{bankId:g,onNavigate:e=>e$(e)},g)'
            ':hsSwitching?null:(0,t.jsx)(tC,{bankId:g,onNavigate:e=>e$(e)}))')
_BACK = ('hsManage&&"home"!==y&&t.jsx("button",{type:"button","data-hs-pref-back":g,'
         'className:"mb-4 inline-flex items-center rounded-lg bg-primary px-4 py-2 text-sm font-medium '
         'text-primary-foreground hover:opacity-90",style:{cursor:"pointer"},'
         'onClick:()=>e$("home"),children:"返回个人偏好管理"}),')
_PICKER_PUSH = 'n.push((0,f.u)(e,hsById(e)?"?view=home":r))'


def repository_link(content, *, html=False):
    # The loading state, desktop toolbar and overflow menu use the same anchor.
    template = (b'<a href="%s" target="_blank" rel="noopener noreferrer"' if html else
                b'"a",{href:"%s",target:"_blank",rel:"noopener noreferrer"')
    old, new = template % UPSTREAM, template % REPOSITORY
    expected = 1 if html else 3
    if (content.count(old), content.count(new)) not in ((expected, 0), (0, expected)):
        raise ValueError('顶栏 GitHub 链接与预期不符')
    return content.replace(old, new)


def render_v3(name, source, *, original_link=False):
    text = _grouped(name, source).decode('utf-8')
    if name == DASHBOARD:
        text = _replace(text, _CARD, _V3_CARD)
        text = _replace(text, _ICON, _helper('client.js') + _helper('panel.js') + _ICON)
    elif name == PICKER:
        text = _replace(text, 'n.push((0,f.u)(e,r))', _PICKER_PUSH)
        if not original_link:
            return repository_link(text.encode('utf-8'))
    else:
        text = _replace(text, '(0,a.useParams)();',
                        'const hsRoute=(0,a.useParams)()?.bankId,'
                        'hsWide=s.useSyncExternalStore(hsPreferenceWatch,hsPreferenceDesktop,()=>false);')
        text = _replace(text, 'N=m.get("view")||"home",',
                        'hsManage=hsWide&&hsPreferenceId(g)&&g===hsRoute,'
                        'hsSwitching=hsWide&&(hsPreferenceId(g)||hsPreferenceId(hsRoute))&&g!==hsRoute,'
                        'N=m.get("view")||"home",')
        text = _replace(text, 'children:["profile"===y', 'children:[' + _BACK + '"profile"===y')
        text = _replace(text, _HOME, _V3_HOME)
        anchor = 'let ln="hindsight.memories.subTab";'
        text = _replace(text, anchor, _DETAIL_HELPERS + _helper('client.js') + _helper('detail.js') + anchor)
    return text.encode('utf-8')


def preview_hashes(root):
    """Developer-only preview from original pinned assets. No writes or overrides."""
    root = Path(root).resolve(strict=True)
    result = {}
    for name, (original, _, _) in BUNDLES.items():
        data = local(root, CHUNKS / (original[:13] + '.js')).read_bytes()
        if digest(data) != original:
            raise ValueError(f'原始脚本校验失败 {name}')
        result[name] = digest(render_v3(name, data))
    return result


def local(root, rel):
    path = root / rel
    if (rel.anchor or '..' in rel.parts or ':' in str(rel) or path.is_symlink()
            or path.resolve() != path or not path.is_relative_to(root)):
        raise ValueError(f'文件路径不安全 {rel}')
    return path


def original_backup(path):
    if not path.exists():
        return None
    with zipfile.ZipFile(path) as archive:
        items = archive.infolist()
        if (len(items) > 90 or len({i.filename for i in items}) != len(items)
                or sum(i.file_size for i in items) > 64 * 1024 * 1024):
            raise ValueError('备份大小异常')
        return {i.filename: archive.read(i) for i in items}


def plan(root, backup, *, legacy=0):
    """Compute both end states before writing. A prior interrupted install can resume."""
    old_manifest = local(root, BUILD).read_bytes() if backup is None else backup[BUILD.name]
    state = json.loads(old_manifest)
    package = json.loads(local(root, PACKAGE / 'package.json').read_bytes())
    if (package['version'] != '1.4.1' or state['version'] != '1.4.1'
            or state['zh_ui']['locale'] != 'zh-CN'):
        raise ValueError('只支持已中文化、带 Codex 偏好分组的 Hindsight 控制台 1.4.1')
    outputs = state['zh_ui']['outputs']
    edits, links, counts = {}, {}, {}
    # A v3 installation only needs the shared header and its references.
    dashboard_hash = state['scripts'][DASHBOARD]['sha256']
    grouped = dashboard_hash in (BUNDLES[DASHBOARD][1], PANEL_HASH)
    installed_v3 = dashboard_hash == V3_HASHES[DASHBOARD]
    if legacy not in (0, 1, 2, 3) or (legacy and (grouped or installed_v3)):
        raise ValueError('旧版本仅用于模拟初始前端')
    for name, (original_hash, v1_hash, expected) in BUNDLES.items():
        source_hash = v1_hash if grouped else original_hash
        if name == DASHBOARD and dashboard_hash == PANEL_HASH:
            source_hash = PANEL_HASH
        if installed_v3:
            source_hash = V3_PICKER if name == PICKER else V3_HASHES[name]
        info = state['scripts'][name]
        old = CHUNKS / (source_hash[:13] + '.js')
        if (info['file'] != old.name or info['sha256'] != source_hash or info['files'] != expected
                or outputs.get(old.as_posix()) != source_hash):
            raise ValueError(f'不匹配的前端版本或缺少原始备份 {name}')
        source = local(root, old).read_bytes()
        if digest(source) != source_hash:
            raise ValueError(f'原始脚本校验失败 {old.name}')
        if installed_v3:
            if name != PICKER:
                continue
            target, target_hash = repository_link(source), V3_HASHES[PICKER]
        elif legacy in (1, 2):
            if name == DETAIL:
                continue
            target, target_hash = _grouped(name, source), v1_hash
            if legacy == 2 and name == DASHBOARD:
                target, target_hash = with_status(target), PANEL_HASH
        else:
            target = render_v3(name, source, original_link=legacy == 3)
            target_hash = V3_PICKER if legacy == 3 and name == PICKER else V3_HASHES[name]
        if digest(target) != target_hash:
            raise ValueError(f'个人偏好脚本校验失败 {name}')
        new = CHUNKS / (target_hash[:13] + '.js')
        destination = local(root, new)
        if backup is None:
            previous = destination.read_bytes() if destination.exists() else None
        else:
            previous = backup.get(new.as_posix())
        if previous is not None and previous != target:
            raise ValueError(f'新资源文件名冲突 {new.name}')
        edits[new] = (previous, target)
        links[name] = (old.name.encode('ascii'), new.name.encode('ascii'))
        counts[name] = dict.fromkeys(expected, 0)
        info.update(file=new.name, sha256=target_hash)
        outputs[new.as_posix()] = target_hash

    # Only the literal anchor in the pre-rendered HTML can change length.
    # Preserve byte lengths in all React Server Component records.
    dashboards = 0
    for filename, checksum in outputs.items():
        rel = Path(filename)
        if not rel.is_relative_to(APP) or rel.suffix not in ('.html', '.js', '.rsc'):
            continue
        path = local(root, rel)
        before = backup[filename] if backup is not None and filename in backup else path.read_bytes()
        if digest(before) != checksum:
            raise ValueError(f'前端引用文件校验失败 {rel}')
        after = before
        for name, (old, new) in links.items():
            if old in before:
                counts[name][rel.suffix] += 1
                after = after.replace(old, new)
        if len(before) != len(after):
            raise ValueError(f'静态资源名长度改变 {rel}')
        if not legacy and rel.name == 'dashboard.html':
            after = repository_link(after, html=True)
            dashboards += 1
        if before != after:
            edits[rel] = (before, after)
            outputs[filename] = digest(after)
    if (len(edits) != 84 + len(links)
            or any(counts[key] != BUNDLES[key][2] for key in links)):
        raise ValueError(f'前端引用数量不匹配 {counts}')
    if not legacy:
        if dashboards != BUNDLES[DASHBOARD][2]['.html']:
            raise ValueError('首页预渲染文件数量不匹配')
        for rel in HEADER_CHUNKS:
            key = rel.as_posix()
            before = backup[key] if backup is not None else local(root, rel).read_bytes()
            if digest(before) != outputs.get(key):
                raise ValueError(f'服务端顶栏校验失败 {rel.name}')
            after = repository_link(before)
            edits[rel] = (before, after)
            outputs[key] = digest(after)
    edits[BUILD] = old_manifest, (json.dumps(state, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    originals = {p.as_posix(): data for p, (data, _) in edits.items() if data is not None}
    if backup is not None and backup != originals:
        raise ValueError('原始备份与前端构建不一致')
    return edits, originals


def read_file(path):
    return path.read_bytes() if path.exists() else None


def write_file(path, data, mode=0o644):
    if data is None:
        path.unlink()
        return
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        if os.name != 'nt':
            temp.chmod(mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def run(action, root):
    if action not in ('check', 'apply', 'restore'):
        raise ValueError(f'未知操作 {action}')
    root = root.expanduser().resolve(strict=True)
    archive = local(root, BACKUP)
    backup = original_backup(archive)
    edits, originals = plan(root, backup)
    steps = []
    target = 0 if action == 'restore' else 1
    for rel, pair in edits.items():
        path = local(root, rel)
        current = read_file(path)
        if current not in pair:
            raise ValueError(f'文件已更改，无法安全覆盖 {rel}')
        if current != pair[target]:
            steps.append((path, current, pair[target]))
    if action == 'check' or not steps:
        return f'{action} 校验通过，待更新 {len(steps)} 个文件'
    if backup is None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
            for name, data in originals.items():
                z.writestr(name, data)
        write_file(archive, buf.getvalue(), 0o600)
        if original_backup(archive) != originals:
            raise ValueError('无法验证原始备份')

    # Publish assets before their references. Restore removes only assets
    # created here and only after the original references are back in place.
    done = []
    try:
        for path, current, updated in sorted(steps, key=lambda item: item[2] is None):
            if read_file(path) != current:
                raise ValueError(f'更新期间文件发生变化 {path.name}')
            write_file(path, updated)
            done.append((path, current))
        for rel, pair in edits.items():
            if read_file(local(root, rel)) != pair[target]:
                raise ValueError(f'写入后校验失败 {rel}')
    except (Exception, KeyboardInterrupt):
        for path, data in reversed(done):
            # Do not roll back across a concurrent edit.
            if read_file(path) == edits[path.relative_to(root)][target]:
                write_file(path, data)
        raise
    return f'{action} 完成，已验证 {len(steps)} 个文件，备份 {archive}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'apply', 'restore'])
    parser.add_argument('--web-root', type=Path, required=True, help='包含 build.json 的网页根目录')
    args = parser.parse_args()
    try:
        print(run(args.action, args.web_root))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f'网页补丁失败 {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
