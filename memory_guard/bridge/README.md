# coding-agents 0.10.1 隔离读取

适配器只为本地验证生成六个入口副本。它不注册钩子，不替换原安装，也不接管项目中单独存在的 Python Codex 钩子或 DSH 偏好插件。副本引用当前源码树，移动源码后请重新生成。第三方文件留在仓库外。写入、修订、任务、偏好、后台维护和恢复由[可信宿主](../README.md)负责。

## 在隔离宿主中回查原件

默认本地网关每次查询启动一个短时 Python 进程。`checked_context` 先读取上下文，再重新打开账本核对修订，任一步失败都不输出候选。网关接收两份回执后另核对修订和项目映射。一次调用共用 4 秒时限，不跨请求保留进程或缓存。绑定宿主的副本仍分两次请求，以便复查外部原件。

`VerifiedHostReader` 默认逐一核对宿主选定的原件。需要按问题检索时，可信宿主可传入同步函数 `allow_mixed_recall(query)`，逐次核对本轮记录限制、项目范围和向量服务的出站许可。仅在它明确返回 `True` 时，才会将非空的当前问题交给引擎的事实、经验和观察混合检索。固定背景和由日历读取器处理的历史问题沿用原路径。引擎预算为 2,000 令牌，检索及初次原件核验限时 2.5 秒，为返回超时提示和复查留出时间。检索结果须能关联到允许的原件，交付前再核对修订和已选来源。

默认 `stage` 生成的副本只能查本地账本。对必须回查 Hindsight 原件的来源，单独启动时只会得到待核验。用 `stageHostCopy(source, output)` 显式生成另一份绑定宿主的副本。两种方式均按固定摘要检查插件源码，均不注册到已安装的客户端。

1. 父进程为每个通道固定项目目录、客户端、库、分支、时区和已审核的来源清单。核对进程身份及真实授权，创建 `VerifiedHostReader(ledger, sources, specs, branch=..., time_zone=...)`。原件失效时它会登记禁用限制。对历史日期沿用本地时间查询，不能用今天的原件代替过去的依据。
2. Codex 子进程使用宿主创建的专用 Node IPC 通道。请求包含 `id, scope, operation, query`，父进程核对预先绑定的范围，返回同一编号的 `{id, data}` 或 `{id, failed: true}`。DSH 在独立宿主进程导入 `host.mjs`，调用一次 `bind(callback)`。回调接收范围、操作和查询。宿主应核对全部范围，不接受工具传来的路径或连接参数。
3. 每次读取在同一通道依次调用 `request(client, project, 'context', query, branch)` 和 `request(client, project, 'revision', '', branch)`。后一次重核实际注入的原件和修订。首份结果仅供网关暂存。通道同一时间只服务一组请求，超时、断线或格式异常后须重建。已明确拒绝的过时读取可在下一问重新查询。

`tests_guard.pg_cycle` 在两个临时项目上测试钩子及 recall、read_page、reflect 工具。Codex 的两个钩子会话共用当时的 MCP 进程，切换恢复目录时重开进程。DSH 由测试端驱动原生插件事件。测试恢复的是本地账本，PostgreSQL 删档和恢复由另外的测试负责。这里只验证程序返回的内容，未运行交互式桌面客户端或生成模型。

## 离线验证

在仓库根目录运行，需要 Git、Node.js 和 Python。未指定本机包路径时，仅验证路由、身份和本地 Python 网关，依赖入口副本的测试会跳过。指定包路径后，还会在临时目录运行六个入口的副本。测试只使用合成配置、临时 Git 仓库和临时数据，结束后自动清理。TAP 输出中的 `# guard-receipt` 行附带 Base64 编码的 UTF-8 JSON，记录实际读取值、修订事件和来源编号。`tests_guard.report` 会自动解码并收录在 `results.node.diagnostics`。

这些测试检查 Codex 钩子的标准输出、MCP 标准输入输出、DSH 插件的待发消息和原生工具返回值。DSH 的事件由测试驱动。测试不启动桌面会话、不调用模型，不能据此推断用户会看到怎样的最终答复。

- 两端分别把版本从 6 更正为 7，检查原会话、新会话、压缩后的背景、长归档后的短追问及工具读数。对同名项目，DSH 在同一代理上切换目录，MCP 为两个目录分别维持一个进程。
- 先恢复指定任务，再切换主题，最后输入“继续”。验证候选任务、等待选择的提示和禁止执行标记，并对比两份任务库的读取前后内容。
- 先确认原始记录可读，再禁记来源或撤销依据。检查原会话、历史注入、固定背景及工具读取，确保无关事实仍然可用。对子会话另测主会话可读的偏好和项目记录。
- 暂时移走 Codex 测试库，检查 DSH 仍能独立恢复任务。在两端的临时任务库上持有排他锁，触发实际网关超时，确认先前页面的部署日期没有进入故障提示。

~~~powershell
node --test --test-reporter=tap tests_guard/test_bridge.mjs
$env:MEMORY_GUARD_TEST_PACKAGE = 'C:\packages\coding-agents'
node --test --test-reporter=tap tests_guard/test_bridge.mjs
~~~

## 检查点不可用时

M038 检查任务库暂时不可用但项目账本和来源限制仍可核对的情况。测试先在两端写入合成检查点，再暂时移开各自的测试任务库。重新提问时，Codex 钩子、DSH 待发消息、MCP 和 DSH 原生工具都要提示只读降级，检查点列表为空，`允许执行` 为 `false`。`hindsight_reflect` 的 `verified_answer` 此时是降级提示。测试随后恢复文件，检查任务可重新读取且不会自动执行。

提示中的 UTC 时间来自最近一次已核验的**检查点写入**。它不能证明原进程仍在运行，也不能确认后续进度。仅当任务库与项目账本在写入时都使用 SQLite 的 `DELETE` 回滚日志模式，才会在同一事务中保存这份时间记录。时间记录只含去标识的任务、分支和来源信息、时间及校验摘要。它不保存任务正文或授权。若缺少记录、来源已禁用、匹配多项任务或账本身份无法确认，不显示具体时间。任务服务恢复后仍须先核对原运行状态、回执和当前权限。

在仓库根目录设置好前述 `MEMORY_GUARD_TEST_PACKAGE` 后，可仅复测这一项。确认 Node 输出中该项实际执行，未标为跳过。组合报告的 `results.node.diagnostics` 中，查看 `scenario` 为 `M038` 的 `times`、`filesUnchanged`、`checkpointBodiesExposed` 和 `recovered`。整个项目库缺失或网关超时的行为另见下文。

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_degraded
node --test --test-reporter=tap --test-name-pattern=M038 tests_guard/test_bridge.mjs
~~~

## 在新目录单独运行

以下示例在独立 PowerShell 7 窗口运行。先将包路径替换为已安装的 0.10.1 根目录，目标目录须在源码树和原包目录外且尚未创建。脚本核对版本和六个入口的文件摘要。示例使用临时目录、独立配置与合成记录。

~~~powershell
$package = 'C:\packages\coding-agents'
$base = Join-Path ([IO.Path]::GetTempPath()) ('memory-guard-' + [guid]::NewGuid().ToString('N'))
$project = Join-Path $base 'demo'
$copy = Join-Path $base 'copy'
New-Item -ItemType Directory -Path $project -Force | Out-Null
node memory_guard/bridge/stage.mjs $package $copy
if ($LASTEXITCODE -ne 0) { throw '无法生成隔离入口' }
$env:MEMORY_GUARD_HOME = $base
$env:MEMORY_GUARD_PYTHON = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$env:HINDSIGHT_CONFIG = Join-Path $base 'isolated.json'
$env:MEMORY_GUARD_ENABLED = '1'
$identity = node memory_guard/bridge/identity.mjs codex demo $project
if ($LASTEXITCODE -ne 0) { throw '未确认目录身份' }
@{
  mapPathToBank = @{ $project = 'demo' }
  sessionContext = @('page:memory-guard-current')
  harnesses = @{ codex = @{ memoryGuardIdentities = @{ demo = $identity } } }
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $env:HINDSIGHT_CONFIG -Encoding utf8
'{"client":"codex","project":"demo","claim":{"subject":"demo","attribute":"build"},"event_id":"e1","source":"doc1","kind":"world","value":"6"}' | python -m memory_guard ingest
@{cwd=$project; prompt='demo'; session_id='qa'} | ConvertTo-Json | node (Join-Path $copy 'dist/codex-hook.js')
~~~

仅在新启动的隔离进程设置开关。MEMORY_GUARD_ENABLED 设为 1 才会读取网关。未设置、设为 0 或其他值时，隔离入口不交付记忆，也不会回到上游服务。MEMORY_GUARD_PYTHON 可省略，默认调用 python。配置文件必须是 MEMORY_GUARD_HOME 内的绝对路径。

禁用、子会话、身份未确认或读取途中切换项目时，钩子不注入内容，工具拒绝读取。对于已核实且允许读取的项目，单次网关调用限时 4 秒。项目库不可用、网关超时或修订在交付前变化时，钩子仅提示本端查询失败或超时，工具返回错误。提示要求向用户说明限制、重新核验现状，并禁止根据旧记录或其他客户端的数据执行任务。

| 入口 | 启用后的行为 |
| --- | --- |
| codex-hook.js | UserPromptSubmit 使用当前工作目录和本轮问题。autoInject 为 none 时跳过自动召回。 |
| codex-sessionstart-hook.js | 配置了非空 sessionContext 时提供已核验背景。忽略原始页面与 mental model 正文。 |
| codex-live-hook.js、codex-stop-hook.js | 不消费待发提示，不上传记录，不做后台同步。 |
| dsh.js | 按当前执行者的工作目录读取。首次提问与后续提问均按本轮主题召回，清理待发消息中的旧 plugin:hindsight 注入。若 autoInject 为 none 且显式配置非空 sessionContext，只在首次步骤提供已核验背景。原生工具每次调用都确认目录。 |
| mcp-server.js | 由 HINDSIGHT_MCP_HARNESS 指定 codex 或 dsh。项目目录来自 HINDSIGHT_MCP_PROJECT_CWD 或进程工作目录。仅开放 list_pages、search_pages、read_page、recall 和 reflect 五个 hindsight_ 只读工具。 |

## 返回内容与宿主职责

这些入口只读取本地证据。单库试用的阶段控制、删除计划和备份恢复均由[可信宿主](../README.md#单库试用与停止条件)单独管理。启用副本读取不会开启上述功能。

- 页面工具使用单一虚拟页 `memory-guard-current`。`hindsight_reflect` 的 `answer` 保留证据上下文，`revision` 是快照标识。程序可以直接判定时，另有 `verified_answer` 字段，可能包含“待核验”、降级或等待选择的提示。缺少该字段时只取得上下文。钩子仍只向宿主注入上下文，宿主负责形成最终回答并在发出前复核，任何工具结果都不授予操作权限。
- 副本通过 `python -m memory_guard bridge` 读取本地账本，普通问题调用 `respond`，不访问在线服务、历史页面摘要或生成模型。来源标识以 `hs-` 开头的外部依据需要宿主通过 `read_verified` 或 `RecallGate` 实时回查。外部决定的历史查询由宿主调用 `verified_history.recall_decision`，并明确指定查询时刻。
- 本地决定的历史问答需要宿主在项目库、客户端或全局配置中设置 `memoryGuardTimeZone`，支持 `UTC` 或固定偏移，如 `UTC+08:00`。该选项不自动推算夏令时，省略年份时按指定时区的查询当年解释。桥接支持指定一个明确日期和唯一对象的本地 `decision` 记录，例如“离线同步在 2026 年 6 月 2 日和现在分别用什么方案？”或“通知通道在 2026 年 3 月 3 日实际用什么方案？系统当时能确认吗？”缺时区、对象不明、同一天内有变化却未给时刻时，应先核对相关信息。更复杂的时间或范围比较由宿主处理。
- 每次交付前复查项目指纹、分支和网关快照标识。DSH 只采用最后一条用户或目标消息作为提问。检索跳过已标记的历史区块，超长输入优先保留末尾的新问题。已进入宿主历史的文字无法由适配器撤回。能识别的子会话不读取记忆。若 MCP 宿主没有子会话标识，需为子会话单独启动进程并设置 `MEMORY_GUARD_SUBAGENT=1`，或不给子会话绑定该工具。
- 停用时在启动入口副本前设置 `$env:MEMORY_GUARD_ENABLED = '0'`，已运行的 MCP 或插件进程需由宿主结束后再以新环境启动。该开关只控制副本的读取，不能停止独立的宿主写入与后台任务。上面的手工示例结束后，关闭示例窗口，按需保留或清理本次生成的 `$base` 目录。

## 项目身份与迁移

- mapPathToBank 采用显式绝对路径和稳定库标识，目录显示名不参与路由。可以分别放在 harnesses.codex 与 harnesses.dsh 下。同名目录使用独立标识，内层明确映射优先。矛盾别名、空的内层映射、未登记的嵌套 Git 仓库及未知标识都会拒绝读取。普通子目录沿用父目录映射，需要隔离的子项目应显式登记或设为空字符串禁用。
- 分支由宿主配置显式提供。例如在 banks.demo 中设置 memoryGuardBranch 为 main。也可在客户端或路径配置中设置，库配置优先。默认空字符串，仅读取未绑定分支的记录。绑定分支时，读取前与交付前各核对一次 git symbolic-ref HEAD。配置与实际分支不符、分离 HEAD、无 Git 仓库或无法检查时均拒绝读取。用户文本、工具参数与旧缓存都不能选择分支。
- 每个客户端的每个项目都必须在 memoryGuardIdentities 中登记固定指纹。指纹绑定客户端、项目标识、卷与目录文件身份，Git 仓库还绑定 .git 目录或文件身份。重建仓库后需重新核实并登记。读取入口不会自动登记或更新指纹。请把配置存放在项目外由可信宿主管理的目录中。
- 同卷移动保留目录文件身份时，核实归属并更新路径映射，保留原库标识和指纹。复制到新卷或重建目录后，先独立核实归属，再用 identity.mjs 重新计算指纹。旧址的新项目分配新库并单独登记指纹。无需为显示名变更重建库。

同库多工作树需明确列出所有工作树和各自分支，并用 git rev-parse 核对各工作树的 Git 公共目录一致。以下为两个目录均已核实归属后的客户端配置片段。两处指纹分别由 identity.mjs codex demo 加上对应绝对目录生成。缺少目录、分支重复或与其他分支配置冲突时，读取会被拒绝。

~~~json
{
  "harnesses": {
    "codex": {
      "mapPathToBank": {"C:/work/main": "demo", "C:/work/release": "demo"},
      "memoryGuardIdentities": {"demo": {"主目录指纹": "main", "发布目录指纹": "release"}}
    }
  }
}
~~~
