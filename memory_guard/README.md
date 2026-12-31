# 项目记忆校验与隔离验收

本目录提供给可信宿主调用的 Python 模块和[只读接入副本](bridge/README.md)。直接运行下面的示例只会创建临时账本。项目不会自动安装插件、改变 Hindsight 设置、启动调度器或把既有对话导入账本。

## 先验证更正和恢复

在仓库根目录用 PowerShell 7 和 Python 3.11 运行。示例使用标准库、可创建硬链接的本地临时目录和合成记录。两次投递同一更正后，修订号应保持 2。程序读取新值时，相关页面还在等待后台复核。最后从更正前的备份创建离线副本，用独立保留的当前账本和隐私限制重放修订。

~~~powershell
@'
from pathlib import Path
from tempfile import TemporaryDirectory
from memory_guard import Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.recovery import recover_project

with TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    home = base / 'live'
    scope = Scope('codex', 'example')
    claim = dict(subject='driver', attribute='version')

    def send(mode, **data):
        return dispatch(mode, home, dict(client=scope.client, project=scope.project, **data))

    send('init')
    send('register', page='release', claims=[claim])
    send('ingest', claim=claim, event_id='e1', source='doc1', kind='world', value='6')
    ledger = Ledger(home, scope)
    backup = base / 'before.sqlite3'
    ledger.backup(backup)
    fix = dict(claim=claim, event_id='e2', source='doc2', kind='user',
               value='7', action='correct', expected=1)
    for _ in range(2):
        assert send('ingest', **fix)['revision'] == 2
    query = 'driver 当前版本号是多少？只答版本号。'
    reply = send('bridge', query=query)
    assert reply['answer'] == '7' and reply['injected'] == ['doc2']
    progress = send('progress', event_id='e2')
    assert progress['saved'] and progress['old_disabled'] and not progress['pages_verified']
    restored = base / 'replayed'
    recover_project(ledger, backup, restored, expected=2)
    after = dispatch('bridge', restored,
                     dict(client='codex', project='example', query=query))
    assert after['answer'] == '7'
    print(reply['answer'], progress['pages_verified'], after['answer'])
'@ | python -B -X utf8 -
~~~

预期输出为 `7 False 7`。中间的 `False` 表示页面仍未核验。示例结束后临时目录自动清理。要逐步调试，可以用 `python -B -X utf8 -m memory_guard <命令>` 调用同一个分发器。先将 `MEMORY_GUARD_HOME` 设为独立测试目录的绝对路径。每次从标准输入读一行 UTF-8 JSON，含换行最多 65,536 字节。每条请求都须包含 `client` 和 `project`。

| 命令 | 用途和必要条件 |
| --- | --- |
| `init` | 为 `codex` 或 `dsh` 下的稳定项目标识创建账本，返回项目修订号。 |
| `register` | 用 `page`、`claims` 登记页面需要核实的事项并排队。已登记页面要换一组事项时需新标识。 |
| `ingest` | 宿主提交经过核实的 `claim`、`source`、`event_id`、`kind` 和适用的 `value`。写入前检查禁记及来源。 |
| `resolve` | 按完整 `claim` 查询本地账本，可指定生效时刻 `at` 和获知截止时刻 `known`。用于核对记录，外部依据仍需凭原件再次核验。 |
| `progress` | 按 `event_id` 读取 `saved`、`old_disabled`、`current_status`、`pages_verified` 和各页的 `jobs`。没有关联页时也不会报页面已同步。 |
| `checkpoint` | 已有项目内保存 `task_id`、`changes`、`expected_revision` 和 `event_id`。首次保存任务的预期修订号为 0。 |
| `bridge` | 只读。可传 `query`、宿主选定的 `branch`、`time_zone` 和 `operation`。默认返回证据与回答，`operation=revision` 仅取快照标识及空上下文。按日期查本地决定时，宿主须指定 `UTC` 或明确的 UTC 偏移。 |

**修订号有不同用途。** `ingest` 返回项目事件序号，用于下一次有条件写入。任务号对应独立任务修订。只读网关的 `revision` 还反映时间边界、来源停用和任务变化，只在同一作用域内用来比较快照。不要把它传给 `expected`。

## 宿主如何接入

### 保存前先检查来源

- 宿主从已验证的客户端、项目、会话和分支取得作用域。命令行用于可信操作，不能把模型生成的 JSON 当作写入授权。项目、来源、事件和任务的标识使用无正文的稳定编号。账本按客户端和项目分开，隐私限制按客户端保存。
- 每轮分配稳定的 `turn_id`，派生材料用 `sources` 列出父轮编号。禁记轮传 `record=false`，子会话传 `subagent=true`。被排除时返回 `excluded`。宿主还要在传给模型、写入队列、补交、学习和每次实际重试前调用 `PrivacyStore.guard`，结果为 `None` 时停止该项。直接调用 `Ledger.record` 或 `TaskStore.checkpoint` 时，须由宿主先做同样的检查并绑定 `turn_ref`。宿主未标注的转述可能无法追踪。
- `Claim` 按对象、属性、环境、分支、构建和尝试次数区分事实。立项、代码、部署、验收、决定和配置分别要求 `registration`、`commit`、`runtime`、`test`、`decision` 和 `configuration` 来源。运行回执需要环境，测试回执需要构建和尝试编号。宿主负责核实这些回执的真实性。
- 新事实使用 `fact`。真实变化用 `change` 保留原生效区间，记错后用 `correct` 排除错误历史，无替代值的撤回用 `withdraw`。后三种都要带当前项目的 `expected`。仅撤掉某份依据时用 `remove_source`。撤回和移除来源使用 `kind=user` 且不带替代值。重试保留原事件编号和内容，旧修订冲突时重读并核对变化。

需要把用户原文交给隔离引擎时，宿主先核实项目与库的对应关系，准备同客户端的隐私库，再用 `guarded_retain.GuardedRetain(ledger, sources, bank_id=bank_id)` 创建写入器。同一轮的写入须由宿主串行处理。调用 `await writer.retain(turn)` 时传入宿主核实的 `turns.HostTurn`。该入口只接受完整、未引用的用户轮次，先检查禁记与派生来源，再核对 Hindsight 1.4.1 实例的追踪记录器和配置。仅在专用进程关闭追踪或只记元数据时才允许提交。完整追踪、额外的记录器或无法核实的配置都会阻止提交。

收到 `retained` 表示原文已回读核对。`duplicate` 表示既有文档一致，`conflict` 时不会覆盖，`review` 时先核实写入结果再考虑重试。提取事实仍需单独核验。此入口仅预防本进程新增原文留下完整追踪，无法清除旧记录、撤回在途请求或限制其他进程。

### 读取、回答和定向刷新

1. `reader.read` 生成受字节预算限制的证据，默认 1,800 个 UTF-8 字节。`delivery.respond` 为可判定的问题生成简短答复，遇到一般问题可回传证据，或调用宿主提供的生成函数。只有可信宿主能构建传给 `deliver` 的结构化记录。自由文本仍可能答错。结合 `method`、`retrieved` 和 `injected` 检查回答依据。已送出的旧文字须显式更正，修订变化后重新取证。
2. 外部依据由宿主提供已获授权的引擎、请求上下文、唯一对应的库及逐条核过的 `SourceSpec`。通过 `HindsightSources.resolve` 对照原文片段、修订和事实。外部事实编号变动时只接受唯一匹配。需要现查时用 `reader.read_verified` 或 `RecallGate(ledger, sources, manifest, branch=...).recall(query, mixed=True)`。后者用同一 2,000 令牌上限检索事实、经验和观察，默认 `mixed=False` 只查观察。原始前五条、去重来源、额外修订和实际注入分别记录。外部查询限制或失败时保留可独立核实的本地记录。流式交付外部证据时用 `stream_verified` 逐段复查。
3. 本地历史比较由宿主向 `answers.timeline` 传入一组 `(Claim, 生效时刻, 获知截止时刻)` 及明确时区。用 `None` 选择当前时刻，用 `'当时'` 将获知截止时刻设为同一生效时刻。结束边界不含该时刻。外部决定的单时点核对可用 `verified_history.recall_decision`，由宿主指定对象、分支和时间。只在检索前五条直接命中适用原件或经观察追溯至该原件、且回查成功时使用。延后交付时仍需复核快照与原件。
4. 页面校验扩展入口为 `memory_guard.validator:CandidateValidator`。仅在隔离引擎中配置该扩展，并在启动前通过 `bind_page(bank_id, mental_model_id, pages)` 绑定需要核对当前修订的页面。未绑定页面只检查可识别的正文冲突。预览会消耗令牌，验收还需实际提交候选、检查拒绝事件和独立回读。标题、首段及正文的冲突最多重写一次，持续冲突时检查来源并显式刷新。用 `Pages.verify` 或 `HindsightSources.verify_page` 核对写入版本、原件及引用。服务写入成功后仍要检查 `progress`。
5. 宿主按库调度 `Maintenance(ledger, daily_limit=..., per_refresh=...).step(prepare=..., commit=...)`，一次处理一项。准备阶段返回候选与实际总令牌，提交阶段须短时、同步、可去重，返回写入快照和独立回读。多个外部写入方还要在目标端做有条件写入。缺失用量时保留预留额度，超额后停止刷新。检查 `usage()`、`paused()` 及待办原因，预算不足时仍要执行读取校验。

### 跨会话任务和偏好

- 用 `TaskStore.resume` 只读恢复。多个未完成任务返回 `choose`，先列候选。选定后核对分支、环境、构建、尝试编号和原进程。`track` 时只跟踪，`verify` 时先查运行状态和回执。检查点并发更新遇到冲突时保留两份增量，重读后再合并。任务租约和用户授权各自独立。
- 操作提议及实时确认由宿主调用 `propose` 和 `confirm`，核实当前回复对应的会话、轮次、提议项、修订和来源。归档文本不能证明 `origin='live_user'`。仅在授权有效时调用 `execute_once`，目标系统应以 `operation_id` 去重。回执不明时先查询原操作，取得证据再 `reconcile`。经验只能提供排查建议，版本或环境改变时重新验证。
- 偏好由 `turns.scan_turns` 回查独立的用户原话，排除临时要求、转述、已撤回和禁记来源。已核实、完整且明确跨项目的意图可直接处理，其余自动推断须有三个独立项目支持。手工设定受保护。子任务用 `PrivacyStore.handoff` 传最少技术字段。
- `PreferenceBatch.run` 支持 `incremental`、`full` 和 `reanalyze`。增量依据宿主单调递增的变更序号，全量可复用相同判断，重新分析按所选模型和规则重判。先以 `dry_run=True` 查看范围与估计，再设 `budget` 和 `token_budget`。更改模型本身不会触发扫描。每个客户端独立调度，宿主必须约束请求用量并提供回执。
- `sync_preferences` 仅向同一客户端已授权的目标替换全局副本。超时重试会重新读取限制和内容。当前桥接用 `for_sync=True` 过滤“仅本机”偏好。其他集成若把本机偏好送入外部模型，服务商仍可能看到它。

## 跑隔离测试并读报告

在仓库根目录运行。`unit_receipts` 只运行 Python 单元测试。`report` 还会在临时目录创建 PostgreSQL，使用专用回环端口，并验证六个客户端入口副本。先将示例路径替换成现有本地依赖所在目录。无需提供服务地址、正式库或外部模型密钥。

~~~powershell
python -B -X utf8 -m tests_guard.unit_receipts
$pg = 'C:\packages\postgresql\bin'
$pkg = 'C:\packages\coding-agents'
$results = Join-Path ([IO.Path]::GetTempPath()) ('guard-results-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $results | Out-Null
$initial = Join-Path $results 'suite.json'
python -B -X utf8 -m tests_guard.report --pg-bin $pg --package $pkg --output $initial
if ($LASTEXITCODE -ne 0) { throw '测试未完整结束' }
$report = Get-Content -Raw -LiteralPath $initial | ConvertFrom-Json
$report.counts
$report.stop
$report.scenarios.M099
~~~

- 组合测试依赖 Python 3.11 的 Hindsight API 1.4.1 环境、`asyncpg`、含 `vector` 扩展及 `initdb` 和 `pg_ctl` 的 PostgreSQL、Git、Node.js 及 `@vectorize-io/hindsight-coding-agents` 0.10.1。部分引擎测试用预设的模型与向量响应。真实召回实验需要 `onnxruntime`、`tokenizers`、`numpy` 和本地 BGE 模型。组合命令默认从 `Path(sys.prefix).parent / 'personal_prefs' / 'model'` 查找 `model_quantized.onnx` 和 `tokenizer.json`，文件须匹配 [semantic.py](../personal_prefs/semantic.py) 的摘要。单独运行 `tests_guard.pg_recall` 可用 `--model-dir` 指定位置。
- 需要浏览器检查时加 `--ui-root <本地化的 web-ui 根目录> --ui-python <含 Playwright 的 Python 可执行文件>`，另需本机 Chrome。界面加载本地资源和合成 API，桌面历史通过模拟桥连接。浏览器访问记录覆盖同名项目入口，原生桌面宿主仍需单独验证。
- 查看 `counts`、`stop` 和 `scenarios`。各用例的 `tests` 序号从 1 开始，对应 `results` 下各组的 `tests`。缺少模型或 UI 回执时相关用例应显示受阻。负面对照验证了残留也可以让测试进程成功退出，验收时仍须检查对应场景和停止标志。

### 核对组合测试

在报告的 `results.<组名>.diagnostics` 中核对下列证据。各组也可以单跑，例如 `python -B -X utf8 -m tests_guard.pg_history --pg-bin $pg`。这里的引擎测试均在临时库中使用预设的生成与向量响应。

| 组名 | 检查重点 |
| --- | --- |
| `pg_cycle` | 更正后有两种时序。`cycle` 先放行旧刷新，再重处理原件。`renumber-before-release` 等旧事实换号后才放行，另查已发文字的更正、旧片段拦截、工作线程重启和备份恢复。后一组由程序回答，单独保留各阶段原会话与新会话的结果。 |
| `pg_history` | 同库保留旧观察及新旧事实，核对历史、当前和当时可知的差异。对照原始前五、实际注入和程序回答，检查撤回、依据丢失与交付前变更。 |
| `pg_guarded` | 核对完整追踪下写入被拦截。关闭追踪或仅记元数据时，检查禁记轮零派发、删除后标记消失且其他文档保留。 |
| `pg_erasure`、`pg_expiry`、`pg_cleanup` | 分别验证各追踪策略的即时残留、内置过期清理及单库离线修复。过期测试只调整合成追踪的时间戳，模拟 23 和 25 小时后手动执行维护。离线修复另查混合片段、回滚、重试和恢复清单。后两项成功时，仍须保留即时删除失败的判定。 |

运行 `node tests_guard/bridge_latency.mjs --output (Join-Path $results 'bridge.json')` 可单独测本机只读桥。输出文件须为新文件。每端分别检查两个项目的首次访问、24 次普通查询和 4 次预期为空的查询。`ordinary.p95_ms` 包含普通查询的全部尝试及交付前复核。计时范围限于本地账本与网关，不含正式宿主、在线检索及回答生成。

### 可选的本机模型诊断

仅在已备妥可信的本机 `llama-server` 和兼容的 GGUF 模型时执行。下列命令沿用上面的变量，输入为合成材料。先冻结输入，保留原始回答及程序交付，用同一份模型和运行程序做引擎联合测试，再把证据关联到新报告。输出目录应位于源码树外，重复实验用新文件名。

~~~powershell
$runner = 'C:\packages\llama\llama-server.exe'
$model = 'C:\packages\llama\local.gguf'
$answers = Join-Path $results 'answers.jsonl'
$joint = Join-Path $results 'joint.json'
$final = Join-Path $results 'evaluated.json'
python -B -X utf8 -m tests_guard.local_eval --evidence $initial --runner $runner --model $model --output $answers
if ($LASTEXITCODE -ne 0) { throw '回答诊断未完成' }
python -B -X utf8 -m tests_guard.pg_local --pg-bin $pg --runner $runner --model $model --output $joint
if ($LASTEXITCODE -ne 0) { throw '联合测试未通过' }
python -B -X utf8 -m tests_guard.report --pg-bin $pg --package $pkg --output $final --answer-receipt $initial --answers $answers --joint $joint
~~~

保留 `answers.inputs.json` 和原始 `suite.json`。若需复核，可用 `--reviews` 提交逐题 JSON，键为回答编号，值包含该条原交付文本的 `ledger.fingerprint` 摘要 `digest` 及具体理由 `reason`。复核不覆盖自动判分。单独的 `tests_guard.run_holdout` 使用 `--runner`、`--model`、`--output`，另加 `--transfer` 选择交接补测。留出题与已看过答案的回放分开记录。可答题的拒答或超时计错。独立性、样本量和真实宿主时延需另行评估，回归通过数无法证明推广指标。

### 只读回放与推广条件

将 `$holdout` 设为 `run_holdout` 保存的 `.jsonl` 路径，运行 `python -B -X utf8 -m tests_guard.replay $holdout`。同目录必须有同名的 `.inputs.json` 和 `.scores.json`。程序核对冻结输入与原始分数，用原回答重放当前交付逻辑，不调用模型。`original`、`report` 和 `changes` 分别保留原始成绩、回放成绩和变化。若有独立保存的三份文件摘要，可向 `replay(path, expected=hashes)` 传入以文件名为键的 SHA-256 字典。缺少独立摘要时只能检查内部一致性。

下例在 Python 中核对四份已解析的 JSON。`report` 是隔离报告，`scores` 和 `inputs` 来自同一次原始留出评测，`timing` 为单独的计时回执。

~~~python
from memory_guard.erasure_status import summarize_erasure
from memory_guard.readiness import assess_readiness

erasure = summarize_erasure(report['results'])
status = assess_readiness(report, scores['checked'], timing,
                          manifest=inputs['frozen']['manifest'])
print(erasure['stop'], erasure['reasons'])
print(status['pilot'], status['rollout'])
~~~

核对 `ratios` 中单侧 95% 下限。前五命中、现行决定、任务恢复的目标分别为 95%、98%、95%。后两项还核对回答正确且注入目标证据的比例，分别见 `current_grounded` 和 `task_grounded`。人工选题与离线回放无法证明样本独立同分布。本机桥接计时无法证明真实宿主的普通召回 P95 达到每端不超过 1,500 毫秒的目标。此检查默认没有试点确认，不授予权限，也不验证实际备份是否成功。

### 直接读取检查

运行 `python -B -X utf8 -m tests_guard.field_run --output (Join-Path $results 'field.jsonl')` 可在新的临时项目中核对现行决定、任务交接和资料缺失三类问题。程序先冻结问题、答案和源码摘要，再为每题重新打开本地读取入口，核对交付前的修订号。它不调用生成模型。只答单个字段时按原值严格比对。缺证据时附加说明也会影响严格匹配，详情见 `comparison` 下的 `pending_notice` 和逐题回答。

复测请改用新文件名并加 `--replay`。练习题和答案已随代码公开，后续运行均用于回归。检查点证据位于任务摘要，项目事实使用读取结果的证据编号。表中前五条针对本地读取，不计入语义检索或真实宿主的性能统计。

## 停止、回退与恢复

1. 在副本中计算对照结果，正式输出保持原路。若发现串库、泄露、越权、撤回后复活或未清理的受控数据，停止扩大试用，保留脱敏回执和限制。单库试用须先另行确认，备份配置与数据，逐项核验读取、定向刷新和召回。
2. 回退时先停止宿主安排新任务，等在途写入结束，复核已提交回执，再关闭隔离入口。只有能继续执行禁记、撤回和来源检查的读取路径才可恢复。旧读取路径无法保证这些限制时，暂停受影响的读取或操作。
3. 用 `Ledger.backup` 创建单项目快照，并单独保留当前修订账本和客户端隐私限制。上例的 `recover_project` 也可通过 `python -B -X utf8 -m memory_guard.recovery --help` 查看命令行参数。恢复目标须在权威目录外、父目录存在且目标尚未创建。事件前缀不符、当前修订改变或隐私限制无法核实都会阻止发布。副本不复制旧授权、任务、缓存页、偏好正文和工作租约。恢复后偏好学习暂停，页面重新排队，先复核原件与任务再开放使用。

## 经授权的删除与核查

彻底删除需要明确授权。应先阻止旧内容继续流转，分别记录停用、清理和核查状态。不要依据一次空召回承诺已彻底删除。

- `PrivacyStore.erase` 先排除关联轮次，再按各存储端回执报告进展。`LocalCopies` 只覆盖所管理的六层文件、关联偏好及一个离线备份，保留期从策略读取。备份恢复前重放删除标记，过期清理由宿主调用 `expire()`。`erase_project` 处理已停写项目中有归属的本地账本和检查点，混合来源及未确认任务需另查。
- 另查 Hindsight 原文、分块、事实、观察、页面历史、任务载荷、模型追踪和其他副本。完整追踪及随文档删除策略下都应单查无库归属的追踪。追踪过期维护与即时清除分开验收。新增追踪仅保存元数据也不能清除既有正文。
- `trace_cleanup.review_traces` 仅适用于专用单库离线副本。宿主须独立确定原件、归属轮次和具体追踪编号，无库标识的行另需来源证据。先在只读连接核对预期变更，取得对该次核查摘要的明确批准，并提交对应禁用标记。确认全部相关写入已停后，才可由宿主在该副本上调用 `apply_review`。它仅替换经核对的向量请求中完全匹配的规范原文片段。遇到来源不明、记录变化、混合库或不支持的输入时保留待核实状态。处理后再由独立连接核查，确认保留了其他来源及用量信息。
- 没有归属记录的转述、宿主对话、外部推理、其他进程、磁盘快照和物理介质都需另行说明覆盖范围与保留期限。上述接口只处理各自管理的逻辑记录。
- 用 `erasure_status.summarize_erasure` 分开查看各策略残留、离线修复、过期清理和未覆盖范围。本地逐层结果另用 `erasure_status.local_progress(local, project, backup, restored=checked)` 核对。前三项分别传入 `LocalCopies.erase`、`erase_project` 和 `restore_manifest` 的同范围回执。只有独立检查恢复副本后才能传 `checked=True`。仍在保留期内的离线备份需单列。
