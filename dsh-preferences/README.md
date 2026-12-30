# DSH 个人偏好 · Hindsight

源码随 1900zyh/-Hindsight-Agent- 主仓库维护，位于 dsh-preferences 目录。
从主仓库克隆或下载后，先进入本目录，再执行下文的安装和测试命令。
DSH 与 Codex 的代码收纳在同一仓库，各自的运行配置、个人数据与模型绑定继续隔离。

## 引用校验与失败恢复

已有偏好比对固定参考前置并独立成消息，缓存策略跟随每个模型配置，支持自动、隐式、显式和不发送参数。
未知模型的自动模式不发专用参数，只有点击主页“测试缓存能力”并观察到真实缓存创建与后续读取后，才自动使用已验证的 cache_control 协议。
测试只发送两次以内的合成请求，不读取偏好，不启动提取。名称或接口改变后需重新验证。
显式模式仅适用于支持此 OpenAI 兼容参数协议的接口，不发送参数也无法强制关闭上游隐式缓存。
Codex 与 DSH 的归属前缀、模型绑定和用量统计均独立。
缓存参数被拒绝时最多回退一次普通请求，不绕过真实限流和认证错误。
service.py --status 的 comparison_cache 字段提供比对 Token 汇总，读取命中与创建 Token 分开计数。
统计兼容 OpenAI、DeepSeek 与 Anthropic 风格返回，缺失字段显示未知。
统计保留最近 30 天的日期、配置指纹、数量和耗时，不记录正文、密钥或接口地址。

模型改写事实引用时，最多追加一次只修复引用的请求，返回引用仍须与事实原文逐字匹配。
事实候选阶段不会把同段落中无关偏好的条件串到其他条目，后续用户原话核验继续检查完整条件与例外。
中文场景中的普通斜杠分隔不会再误判为本机路径。真实路径、邮箱和凭据的保存限制保留。

普通超时和网络失败仅退避当前任务，未尝试任务优先。真实限流和认证失败继续保留服务级等待。
连续 3 次内容校验失败后保留加密任务并转为待检查，手动重试仅释放该任务的一次内容校验尝试。
无法本地保存的候选单独加密保留，不阻止同批有效候选处理，也不会自动启用仅本机选项。
Codex 与 DSH 的任务、偏好、模型绑定及重试入口保持隔离。

已有提取控件的控制台可运行 dashboard/review_tasks.py --web-root '<控制台目录>' --dry-run 检查，
去掉 --dry-run 后安装。私有网页接口更新后需重载网页进程，记忆 API 和数据库可继续运行。

## 项目事实增量学习

首页卡片和详情页均可选择“全量提取”或“增量提取”，再点击“开始提取”。首次默认全量。成功完成一次全量后默认增量，仍可手动选择全量。全量检查该智能体的历史项目事实，覆盖首次启用时间之前的内容，已成功处理且未变化的事实复用结果。增量只检查新增或变化的内容和保留的待处理任务。

两种模式共用已有来源核验、去重、更正和人工修改保护。全量使用独立扫描游标，不清空增量任务。失败后以相同模式重试会继续本轮。已有另一模式任务时会明确提示，不替换正在处理的任务。界面显示本次模式、检查时间、已检查数量和提取结果，空结果会提示“检查完成，没有新增待提取内容”。

功能安装和升级不会主动创建提取请求。运行中的后台仍按已有设置处理原有任务，用户自行选择模式并启动。Codex 使用 extraction_upgrade.py --backend '<安装目录>/personal_prefs' 检查增量源码补丁，加 --apply --backup '<备份目录>' 部署。该脚本只改 facts.py 和 manual.py，不触发提取、不重置游标、不改变已有模型配置。DSH 通过原安装命令发布新版后端。网页继续使用 dashboard/parity.py 升级。

新增的学习后台与 Codex 当前流程保持一致。它增量发现 DSH 项目事实，使用大模型识别长期工作偏好，发现候选后按需核验 DSH 用户原话。明确长期要求通过核验后可直接生效。普通偏好需要三个独立 DSH 项目支持或人工确认。无法核验的候选不会因重复出现而自动生效。

后台支持语义去重、更正、撤回、来源失效、暂停恢复、失败重试和合并重复提取请求。原话证据和待处理文本使用 Windows DPAPI 加密。模型接收必要的脱敏事实与用户片段。运行记录仅保存枚举状态和数量。已有偏好、候选、人工编辑及同步队列继续保留。

在原安装解释器中安装 requirements-learning.txt，然后使用原参数重新安装插件。首次启用时执行下列命令，将示例版本路径换成安装器实际输出的发布目录。

~~~powershell
& $python -m pip install -r requirements-learning.txt
& $python -I -B -X utf8 setup_dsh.py install
& $python -I -B -X utf8 '<发布目录>/dsh_prefs/service.py' --enable --use-project-facts --incremental-from-now
& $python -I -B -X utf8 '<发布目录>/dsh_prefs/service.py' --status
~~~

--incremental-from-now 首次建立启用时间。早于该时间且未变化的历史事实不进入模型提取，后续新增或变化的事实正常处理。首次会读取事实目录建立游标。该选项不会覆盖已有起点，也不会导入其他智能体的偏好。已启用事实模式时，普通提问仅读取已有偏好并唤醒后台，更正和撤回保留直接用户来源处理。

默认提取模型为智谱 glm-4.7-flash，沿用 Windows 凭据管理器中的既有智谱凭据引用。可通过 service.py --model-settings '<Hindsight安装目录>/manager/llm_settings.py' 接入模型管理。DSH 使用独立的 dsh_preferences 模型绑定，Codex 继续使用 preferences，两边选用的模型可以相同。共享模型管理源码在 model_settings/，不包含个人配置、凭据或记忆。

已有中文控制台和 Codex 提取按钮的安装，可以运行 dashboard/parity.py --web-root '<控制台目录>' --dry-run 检查，再去掉 --dry-run 安装 DSH 提取控件。升级会校验现有内容、生成哈希资源并保留其他补丁。接口继续使用同源、回环和 CSRF 保护，只负责排队。详情页显示提取进度、失败和重试状态，暂停不会因点击提取而自动恢复。

model_settings/install.py --web-root '<控制台目录>' --app-root '<Hindsight安装目录>' 安装五类用途模型面板。安装前备份运行中的配置，先将 model_settings/llm_settings.py 部署至安装目录的 manager/llm_settings.py。模型绑定和凭据引用保存在本机。更新本机接口文件后需重新启动网页服务，记忆 API 可以继续运行。

下文的即时规则与本地 ONNX 学习说明适用于尚未启用事实学习的兼容模式。启用事实学习后，长文本筛选与原话核验使用新的流程。

让 DeepSeek Harness Desktop 在不同项目中沿用你的回复语言、详略、写作风格和工作习惯。插件为 DSH 单独保存偏好，继续使用官方 Hindsight 插件管理项目记忆。安装不会导入 Codex 偏好，也不会修改 Codex 配置。

如果已使用中文 Hindsight 控制台，可以为 [Codex 个人偏好](codex_support/README.md) 和 DSH 启用[网页管理](dashboard/README.md)。从各自的卡片进入详情页，即可查看运行记录、审核候选、搜索、增删改偏好和重试同步。两个智能体各自使用独立的本地数据和记忆库。

## Windows 快速安装

准备好以下环境，再把源码下载或克隆到一个打算长期保留的目录。

- 已至少启动过一次 DSH Desktop，并已配置官方 Hindsight 项目记忆插件。
- 本机 Hindsight API 已运行，允许当前用户通过 `127.0.0.1` 的 HTTP 接口访问。默认端口为 `8888`。仅支持无需令牌的本机接口，请保持服务仅监听回环地址。
- Python 3.11 或更高版本，带 `venv`、`pip`、`Tk` 和 `pythonw.exe`。仅使用命令行时可加 `-NoShortcut`。首次安装需要能下载 Python 依赖。
- 本项目在 Windows 11、DSH Desktop 和 SDK `0.2.2-rc.5`、Hindsight `1.4.1`、官方 coding-agents `0.10.1` 环境验证。插件依赖桌面端事件接口，其他版本建议先预检。

在仓库根目录打开 PowerShell，运行一条命令即可安装。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -History
```

脚本创建或复用当前目录的 `.venv`，安装依赖，注册 DSH 插件，创建专属偏好库，并添加开始菜单入口 **DSH 个人偏好**。`-History` 仅准备历史读取依赖。默认使用规则识别，安装过程不会读取历史消息、下载模型、改动网页或关闭 DSH。

用下面的命令检查插件和服务。若显示尚未加载，请保存工作，完全退出再重开 DSH Desktop，然后复查加载时间。上次加载记录保留在磁盘上，不能单凭它判断进程是否仍在运行。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -I -B -X utf8 .\setup_dsh.py check
```

## 配置其他端口、安装位置或模型

默认参数适合 `~/.dsh` 和 `127.0.0.1:8888`。需要自定义时，复制 [配置模板](config.example.json) 为 `local.json`，编辑后预检并安装。

```json
{
  "dshHome": "~/.dsh",
  "apiPort": 8888,
  "modelDir": null,
  "shortcut": true
}
```

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Config .\local.json -History -DryRun
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Config .\local.json -History
```

| 配置项 | 命令行覆盖 | 用途 |
| --- | --- | --- |
| `dshHome` | `-DshHome` | 应包含 `profiles/desktop/package.json`。留空值 `null` 时依次使用 `DSH_HOME`、`~/.dsh`。 |
| `apiPort` | `-ApiPort` | 本机 API 端口，整数 1–65535。管理网页的端口不能代替 API 端口。 |
| `modelDir` | `-ModelDir` | 含两个已校验模型文件的目录。默认 `null`，仅使用规则。 |
| `shortcut` | `-NoShortcut` | 默认创建当前用户的开始菜单入口。关闭后仍可用 `manager` 打开管理器，管理器需要 Tk。 |

`-Python` 可指定解释器。`-DryRun` 会准备虚拟环境和依赖，然后只读检查 DSH 配置及服务。已有依赖时，可以直接运行 `& $python -I -B -X utf8 .\setup_dsh.py install --dry-run --config .\local.json`。路径推荐写成绝对路径，支持 `~`，相对路径以命令执行目录为准。

非默认 DSH 主目录需在下文命令末尾同样加 `--config .\local.json` 或 `--dsh-home <目录>`。安装后，检查、管理、历史和同步都使用当前发布版本记录的 API 端口。要切换服务请先处理旧服务的待同步条目，再重新安装。切换端口不会自动迁移已同步的文档。

## 怎么学习和使用

| 在 DSH 对话中说的话 | 成功完成本轮后的结果 |
| --- | --- |
| 以后用中文回答 | 识别为明确长期要求，直接生效。 |
| 我喜欢简短回答 | 进入候选。相同偏好在三个不同项目库中出现后生效，也可手动确认。 |
| 这次请简洁回答 | 仅影响本次请求。 |
| 本轮不要记录 | 放弃本插件的本轮学习，不改变官方项目记忆插件的处理方式。 |
| 以后 Python 测试用 pytest | 记录在「Python 测试」场景。 |
| 以后终端用 PowerShell | 记录在「终端」场景。 |
| 以后前端开发用 React | 记录在「前端开发」场景。 |
| 以后回复里提到人要 @ 对方 | 保存通用的提及方式，不保存具体账号。 |

插件只处理桌面端主会话中有用户来源标记的输入。排除派生会话、插件注入、回放、未成功完成的回合等。`/plan`、ACP 和无界面模式缺少可靠来源时不参与学习。自动学习只支持预设的偏好类型，原话不会写入偏好数据库。识别规则会跳过过长、归档、引用或疑似含隐私的输入。手动添加的内容以用户编辑的短句为准。

**读取和学习分开判断。** 普通请求带目录、公开链接、代码块，或超过 400 字、超过三个换行时，仍能应用已有偏好。整段技术材料不用于学习，只允许少量格式明确的技术要求匹配固定模板。自动识别不会保存原始路径和网址。归档、明确的退出指令、含凭据或私人信息的输入仍会跳过。单次桥接输入上限为 64 KiB，超出时不读取或学习。

进入另一项目后，插件会从本地读取生效项，当前指令优先。先选具体场景，再看上级场景和通用项。同一级按问题相关性排列，平分时优先手动设置和近期编辑的条目。每个主题只采用一项，每次最多 12 项。场景「刷机」能匹配「给路由器刷固件」，也可以在场景栏使用竖线指定自己的别名，如「摄影|拍照|相机」。

打开 **DSH 个人偏好** 可以查看依据，确认候选，新增、编辑或删除偏好，暂停或恢复学习与应用。暂停不删除记录。对于具体的日志目录等技术设置，手动新增偏好并勾选 **仅本机使用，不同步**。从同步切换到仅本机后，程序会按编号撤下旧的远端文档，撤下成功前请留意待同步数量。仅本机条目仍会在匹配时进入 DSH 模型上下文，请勿填写凭据。管理器仍拒绝完整链接和疑似凭据。

### 为什么网页显示 0 条

网页卡片右上角是 Hindsight 已同步的记忆数。候选和仅本机条目不计入这个数字。新版卡片下方另列本地已生效、候选、待同步和候选进度。进度 1/3 表示目前只有一个独立项目提供依据。在管理器中选中候选并点击「确认并保存」，即可让它生效。若提示待同步，确认服务可用后点「立即同步」。

### 怎么判断插件是否在工作

打开管理器或网页的「运行记录」。插件加载、提问、回合结束、同步会分别记录。加载时间只说明插件启动过。查看最近的提问和回合结束结果，能分辨已匹配、没有新偏好、跳过、模型降级以及启动或同步失败。处理耗时只计算相应环节。旧版没有记录的对话不会补生成事件。

记录只包含时间、事件、结果、预设原因码及耗时。两个本机日志各自最多 64 KiB，轮转时保留最近部分。网页和管理器可查看最近 20 条。网络不通时仍可在管理器查看本地数据。若网页本身不可用或本机接口无法连接，以管理器和本地检查结果为准。

## 历史扫描与日常管理

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -I -B -X utf8 .\setup_dsh.py manager
& $python -I -B -X utf8 .\setup_dsh.py history
& $python -I -B -X utf8 .\setup_dsh.py sync
& $python -I -B -X utf8 .\setup_dsh.py check
```

`history` 预览只显示汇总，使用内存数据库模拟导入。确认结果后单独执行导入命令。

```powershell
& $python -I -B -X utf8 .\setup_dsh.py history --apply
```

导入工具查询 `coding-agent::`、`dsh-`、`dsh::` 前缀的项目目录，只核对标有 DSH 用户对话来源的文档和唯一匹配的本地 `sessions/*/*/*.jsonl.zstd`。项目归属、主会话身份和完成状态都通过时，才分析单一文本块的用户消息。缺少本地会话、项目路径已变化或命名不在支持范围时可能跳过。

同一项目重复表达只算一票。历史导入会跳过已有偏好、待处理的实时条目、已忽略的偏好及相互冲突的方向。重复导入不会累积票数。暂停时不会扫描。日后新增的偏好由插件直接处理。

## 可选的本地中文语义识别

规则未命中时，短句可由本机 CPU 上的中文模型与示例比较。语义结果最高只能成为候选，仍需跨项目证据或手动确认。模型和分词器均由用户单独取得，运行时不会向模型仓库发请求。

使用 `Xenova/bge-small-zh-v1.5` 的量化 ONNX 版，来源为 `BAAI/bge-small-zh-v1.5`。以下命令从 Hugging Face 的固定提交下载到一个新目录。请先确认模型许可及网络环境适合你的用途。

```powershell
$base = 'https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/75c43b069aac4d136ba6bc1122f995fedcfd2781'
$model = Join-Path $HOME '.hindsight\dsh-preferences\models\bge-small-zh-v1.5'
New-Item -ItemType Directory -Path $model -ErrorAction Stop | Out-Null
Invoke-WebRequest -UseBasicParsing -Uri "$base/onnx/model_quantized.onnx" -OutFile (Join-Path $model 'model_quantized.onnx') -ErrorAction Stop
Invoke-WebRequest -UseBasicParsing -Uri "$base/tokenizer.json" -OutFile (Join-Path $model 'tokenizer.json') -ErrorAction Stop
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -History -ModelDir $model
```

如果已有这两个文件，可直接指定 `-ModelDir`，或把文件夹填入 `local.json` 的 `modelDir`，沿用原有配置安装。`-Semantic` 单独使用只安装依赖。安装时会检查字节数与 SHA-256，运行时在首次加载模型前再次验证。

| 文件名 | 大小（字节） | SHA-256 |
| --- | ---: | --- |
| `model_quantized.onnx` | 24010842 | `15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc` |
| `tokenizer.json` | 439125 | `48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26` |

## 数据位置与边界

| 位置 | 内容 |
| --- | --- |
| `<dshHome>/profiles/desktop/cordis.patch.yml` | 添加一条 `hindsight-dsh-preferences` 注册，原插件继续运行。 |
| `~/.hindsight/dsh-preferences/releases/<版本>/` | 插件、Python 模块、运行配置、最近加载记录和可选模型硬链接。 |
| `~/.hindsight/dsh-preferences/models/bge-small-zh-v1.5/` | 经校验的共享模型和分词器。各发布版本通过硬链接共用物理文件。 |
| `~/.hindsight/personal-prefs/dsh/` | 运行记录 `activity.jsonl`、`bridge.jsonl` 和旧版 v2 可选的网页导出位置 `dashboard.json`。 |
| `~/.hindsight/personal-prefs/dsh/preferences.sqlite3` | 生效项、候选、项目标识摘要、暂停状态和同步队列。 |
| `personal-preferences-dsh` | 同步允许同步的生效短句及场景，保留技术标记用于校验归属。 |

- 使用本地数据库作为偏好来源。插件不会将会话原文作为偏好发送给 Hindsight。Hindsight 向量化可能调用你已配置的外部服务。应用偏好时，选中的短句会进入 DSH 的模型上下文。原有官方插件按其配置独立处理对话。
- 本插件不向其他智能体注入偏好。独立的存储、库名和空的库级 MCP 工具列表用于逻辑隔离。有权使用同一台机器或 HTTP 服务的程序仍可能读取这些数据。请使用受信任的本机环境，避免在偏好中输入凭据或私人资料。
- 解析 `~/.hindsight/coding-agent.json` 或 `HINDSIGHT_CONFIG` 指向的绝对文件，参考 DSH 的项目映射、禁用、准入及工作树规则。支持 `{gitProject}`、`{project}`、`{harness}` 模板。遇到不支持的身份模板、重定向的工作区或归属不明确时跳过。多个项目指向同一个库时只算一个来源。
- 本地配置建议用 `local.json`。发布源码前核对暂存清单，排除个人配置、模型、会话、数据库、令牌、日志、缓存、备份及虚拟环境。

## 更新与卸载

从第一版升级前建议先复制本机数据库和配置，关闭旧管理器。首次使用新版时会升级 SQLite 结构，保留已有条目、各项目计数和同步队列。若需退回第一版，请同时恢复升级前备份，旧程序不支持新版数据结构。升级后产生的修改需另行保留。

启用本地模型时，安装器从指定目录校验并一次性导入共享模型。请勿原地改写共享文件或版本目录里的模型副本。同一磁盘必须支持硬链接。若文件冲突或不支持硬链接，安装将停止，可以移除模型配置使用规则识别。旧版本不会被安装器自动删除。

更新仓库后，在同一目录用最初的参数重跑安装命令，保留自定义端口、模型和目录设置。相同版本会复用，升级会切换插件路径。安装记录中包含解释器绝对路径，请保留 `.venv`。需要迁移时，先在新目录重新安装并核对加载时间。升级后如果仍运行旧版本，请保存工作并完整重启桌面端。

```powershell
& .\.venv\Scripts\python.exe -I -B -X utf8 .\setup_dsh.py uninstall
```

卸载移除本插件注册和归属明确的快捷方式，保留个人库、数据库、版本副本及虚拟环境。重开 DSH 可确保旧进程不再使用插件。安装失败时，可能留下尚未注册的发布副本或空的专用库。如果检测到同名外来库、被修改的安装副本或配置正在写入，工具会停止并保留已有内容。

### 可选网页管理

[安装网页补丁和本机接口](dashboard/README.md) 后，在桌面宽度下点击 Codex 或 DSH 卡片的箭头，或选择「管理偏好」。详情页的「全部」「已生效」「候选」「运行记录」使用对应智能体的本机数据。「查看 Hindsight 记忆」可进入原有记忆视图。进入其他项目时，原页面保持不变。

补丁仅适配指定的中文控制台 1.4.1 构建。新版通过同源接口按需读取，无需启动额外服务或启用旧版静态导出。只应连接受信任的本机回环控制台。接入 Codex 前，先检查[可选升级组件](codex_support/README.md)的适用版本。

## 开发验证

在仓库根目录运行。基础环境需要 `requirements.txt`。压缩历史测试需要 `requirements-history.txt` 或 Python 3.14。桌面测试使用 Tk 和 Windows PowerShell，桥接测试需要 Node.js。本项目的测试数据使用临时目录和模拟服务。

```powershell
& .\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests
node.exe --test tests/plugin.test.mjs tests/test_sdk.mjs tests/local-api.test.cjs
```

可选测试会在缺少对应环境时跳过。

- `DSH_TEST_MODEL_DIR` 指向前述模型目录，需安装 `requirements-semantic.txt`。
- `DSH_SDK_ROOT` 指向桌面安装包下的 `resources/app/dsh/node_modules/@deepseek-ai`，用于以真实 SDK 和模拟模型、工具验证事件顺序。
- `DSH_UI_TEST_PORT` 指向已应用补丁的本机网页端口，需安装 Python Playwright 和 Chrome。浏览器只向本机读取页面与静态资源，API 响应由测试提供。单独运行 `python -I -B -X utf8 tests/test_dashboard.py` 即可验证网页。
