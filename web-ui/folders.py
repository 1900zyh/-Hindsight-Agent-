"""Reproducible UI-only patches for the pinned Hindsight 1.4.1 client bundles."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def script(name):
    return '\n' + (ROOT / name).read_text(encoding='utf-8') + '\n'


def once(source, match, replacement):
    if source.count(match) != 1:
        raise ValueError(f'Expected one Hindsight 1.4.1 anchor: {match[:65]}')
    return source.replace(match, replacement, 1)


def dashboard(source):
    start = source.index('function S(){')
    end = source.index('e.s(["default",0,function(){', start)
    original = source[start:end]
    desktop = once(original, 'function S(){', 'function hsDirectory(){')
    state = desktop.index(',[K,T]=t.useState([])')
    rest = desktop.index('let es=t.useMemo(', state)
    desktop = desktop[:state] + ';' + script('directory-state.js') + desktop[rest:]
    # Keep the original table, actions, router and confirmation dialog. Their K and F
    # now point at the visible page and selected folder's total respectively.
    for match, replacement in [
        ('l===R?await ee(R,I):A(l)', 'await ee(R,I),A(l)'),
        ('return U||0!==F||I?', 'return pending||failure||catalog?.length||I?'),
        ('children:e("subtitle")', 'children:zh?"按智能体管理项目。每个项目都有独立的记忆库。":"Browse projects by agent. Each project keeps its own memory bank."'),
        ('onChange:e=>q(e.target.value)', 'onChange:e=>searchFolder(e.target.value),"aria-label":e("search"),title:hsFolderName(current)'),
        ('U&&0===K.length?', 'catalog&&hsFolderBar(groups,current,openFolder,el),pending&&0===K.length?'),
        ('children:e("noSearchResults")', 'children:[emptyMessage,failure&&s.jsx("button",{type:"button",className:"hs-retry",onClick:()=>ee(1,I),children:zh?"重试":"Retry"},"retry")]'),
        ('children:e("columnBank")', 'children:hsFolderName(current)+(zh?"  /  项目":"  /  Projects")'),
        ('children:t.name||t.bank_id', 'title:t.bank_id,children:hsProject(t)'),
        ('t.name&&t.name!==t.bank_id&&', 'hsProject(t)!==t.bank_id&&'),
        ('bank:t.name||t.bank_id', 'bank:hsProject(t)'),
        ('onPageChange:A', 'onPageChange:changePage'),
        ('disabled:!er||el', 'disabled:!er||el||!et.length||pending'),
    ]:
        desktop = once(desktop, match, replacement)
    # Keep the unmodified, paginated upstream component below the desktop breakpoint.
    mobile = once(original, 'function S(){', 'function hsOriginalDirectory(){')
    return source[:start] + script('agent-folders.js') + script('dashboard-folders.js') + mobile + desktop + source[end:]


def picker(source):
    anchor = 'function lh({kind:e="memory",knowledgeBankId:t}){'
    source = once(source, anchor, script('agent-folders.js') + anchor + 'const hsDesktop=hsUseDesktop(d);')
    marker = '(0,o.jsx)(tX,{className:(0,C.f)("transition-opacity duration-150 motion-reduce:transition-none",T&&I.length>0&&"opacity-40"),children:tx.map((e,t)=>{'
    start = source.index(marker)
    # Group only memory banks. Preserve cmdk keyboard navigation, copy, selection,
    # server-side search and the original infinite-scroll sentinel outside the groups.
    end = source.index(',F&&(0,o.jsx)("div",{ref:tN,', start)
    group = source[start:end]
    grouped = once(group, '(0,o.jsx)(tX,{', 'hsPickerGroups(tx,hsDesktop).map(([key,rows])=>(0,o.jsx)(tX,{heading:hsDesktop?hsFolderName(key):void 0,value:key,"data-hs-agent":hsDesktop?key:void 0,')
    grouped = once(grouped, 'children:tx.map(', 'children:rows.map(')
    grouped = once(grouped, '},e.bank_id)})})', '},e.bank_id)})},key))')
    grouped = once(grouped, 'title:e.display_alias||e.name||e.bank_id,children:e.display_alias||e.name||e.bank_id',
                   'title:hsDesktop?e.bank_id:e.display_alias||e.name||e.bank_id,children:hsDesktop?hsProject(e):e.display_alias||e.name||e.bank_id')
    grouped = once(grouped, 'e.display_alias&&(0,o.jsx)("span",', '(e.display_alias||hsDesktop&&hsProject(e)!==e.bank_id)&&(0,o.jsx)("span",')
    # BankProvider reads the committed pathname. Setting the bank before push()
    # would put the incoming bank's header above the outgoing bank's documents.
    grouped = once(grouped, 'R(e),J(!1)', 'hsDesktop&&hsRemember(hsFolder(e)),J(!1)')
    source = once(source, group, grouped)
    source = once(source, 'children:("knowledge"===e?t:B||S)||i("select")',
                  'title:hsDesktop&&"memory"===e&&S?S:void 0,children:("knowledge"===e?t:hsDesktop&&S?hsSelectedLabel(S,B):B||S)||i("select")')
    source = once(source, 'await H(),ea(!1),eh(""),', 'await H(),hsDesktop&&hsRemember(hsFolder(ef.trim())),ea(!1),eh(""),')
    anchor = '(0,o.jsx)(em.f,{placeholder:w("createBankIdPlaceholder"),'
    source = once(source, anchor, '''hsDesktop&&o.jsx("div",{className:"hs-folder-hint",children:ef.trim()?
      (hsChinese()?"所属文件夹 · ":"Folder · ")+hsFolderName(hsFolder(ef.trim())):
      (hsChinese()?"用 codex- 或 dsh- 开头指定文件夹。其他名称默认放入「其他」。":"Use codex- or dsh- to choose a folder. Other names go to Other.")}),''' + anchor)
    return source


def render_js(filename: str, source: str) -> str:
    return {'2104qeq0wn4el.js': dashboard, '3h9dp9ds9c11w.js': picker}[filename](source)
