# Hindsight Agent

Hindsight Agent 为 Windows 用户提供启动脚本、桌面管理器、网页界面定制和 Codex 项目记忆接入。

> **引用与致谢**
>
> 本项目引用了开源项目 [Hindsight](https://github.com/hindsightai/hindsight) 的记忆服务（Hindsight API）和网页控制台（Hindsight Control Plane）。这两个组件需单独安装，当前适配版本为 1.4.1。
>
> 感谢 Hindsight 团队和社区贡献者。Hindsight 采用 [MIT 许可证](https://github.com/hindsightai/hindsight/blob/main/LICENSE)。

| 目录 | 内容 |
| --- | --- |
| [codex](codex/使用说明.md) | 按项目召回记忆、生成回合摘要、恢复中断和补交未送达的摘要。包含 MCP 接口及离线测试。 |
| [memory_guard](memory_guard/README.md) | 隔离验证长期记忆的修订、任务恢复、原件核验和隐私限制。支持在独立副本中对照测试，默认不接管现有安装。 |
| [personal_prefs](personal_prefs/) | 可选的 Codex 跨项目偏好管理器。识别交付习惯，在本机保存候选并将生效项同步至专用库。 |
| [dsh-preferences](dsh-preferences/README.md) | DSH 独立偏好插件、安装器、网页接口与测试。数据和模型绑定与 Codex 隔离。 |
| [manager](manager/README.md) | Windows x64 独立桌面工作空间、WebView2 宿主、服务管理与构建测试。 |
| [web-ui](web-ui/) | 项目分组、导航、主题样式和界面测试。 |
| 根目录 | 负责启动和停止本地 API 与网页控制台的 Python 和 PowerShell 脚本。 |

## 先跑离线测试

使用 Windows、Python 3.11 和 PowerShell。在仓库根目录创建虚拟环境并安装 Windows 数据保护接口所需的依赖。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install pywin32
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s codex
```

这些测试使用模拟服务和临时目录，无需启动 Hindsight 或提供模型密钥。

## 在本机运行

现有安装可使用独立桌面窗口。双击 Hindsight.exe 即可打开管理页面，无需打开外部浏览器。
该窗口使用 WebView2 Evergreen 运行时并继续复用本机后台，关闭窗口保留服务。
构建、依赖、部署文件清单与只读验收见 [桌面窗口说明](manager/README.md)。

DSH 的独立插件源码集中保存在本仓库的 dsh-preferences 目录。
安装与测试请先进入该目录，再按目录内 README 执行。
它包含引用修复、场景斜杠校验、任务独立退避、有限重试及两种智能体的单条重试入口。
现有联合控制台可按其中的 dashboard/review_tasks.py 说明更新提取与重试控件。

1. 在根目录的 `.venv` 中准备 Hindsight API 1.4.1 运行环境，包括 `hindsight-api-slim`、`uvicorn` 和 `pg0-embedded`。根据所选模型服务和数据库配置在本机创建 `.env`。启动脚本按行读取 `KEY=VALUE`。
2. 安装 Node.js 和 npm，在 `web-ui` 目录运行 `npm install`。`run_ui.py` 使用离线模式启动控制台，需要先安装指定版本的依赖。
3. 如要应用定制界面，在 `web-ui` 目录运行 `..\.venv\Scripts\python.exe build.py --dry-run`。确认版本和资源检查通过后再运行 `..\.venv\Scripts\python.exe build.py`。此步骤会修改本地安装的控制台资源。`qa` 下的浏览器检查还需要 Playwright 和 Chrome。
4. 回到仓库根目录运行 `.\start-hindsight.ps1`，检查 [API 健康状态](http://127.0.0.1:8888/health)，打开 [管理页](http://127.0.0.1:9999/dashboard)。使用 `.\stop-hindsight.ps1` 停止服务。
5. 按需将 Codex 的 `UserPromptSubmit` 和 `Stop` 事件指向 `codex/memory.py`，将 MCP 入口指向 `codex/project_mcp.py`。使用虚拟环境中的 Python 和 `-I -B -X utf8` 参数，并保留当前项目的工作目录。详细行为见 [Codex 接入说明](codex/使用说明.md)。

## 记忆的发生时间

完成网页构建后，在 `web-ui` 目录运行下列命令。先预览，核对版本和文件数量后再应用。运行中的控制台需要单独重启网页进程，记忆服务和数据库可保持运行。

~~~powershell
..\.venv\Scripts\python.exe -B memory_dates.py --dry-run
..\.venv\Scripts\python.exe -B memory_dates.py
node --test qa/memory_dates_test.cjs
~~~

表格、详情和按发生时间排列的时间线优先展示独立的事件时间。缺少起止时间时，页面只采纳正文中唯一、完整且有效的 `| When: YYYY-MM-DD` 或中文年月日字段，并标示「正文日期」。日期不含时刻时只显示到日。没有明确日期的条目标为「未注明」，仍能按提及时间查看。带时区的时间戳按浏览器本地时区显示。补丁不改写记忆或检索索引，也不会用提及时间代替发生时间。

## 个人偏好模型与重试

已有偏好比对使用三条独立消息，依次传递固定规则、按编号稳定排序的参考偏好和本次候选。
Codex 与 DSH 使用独立的归属前缀、数据目录和模型绑定。
缓存策略按模型配置保存，支持自动、隐式、显式和不发送缓存参数四种模式。
主页模型详情可保存策略，切换模型时自动跟随该模型的策略，现有及新增项目均使用当前选定配置。
自动模式对未知模型不发专用参数。点击“测试缓存能力”会发送最多两次合成请求，只有观察到首次创建与后续读取，
且返回内容校验通过，才为当前模型和接口记录已验证的 cache_control 协议能力。
模型名称或接口地址改变后原验证失效。显式模式用于确认支持此 OpenAI 兼容协议的接口，不等于兼容任意厂商的原生协议。
“不发送缓存参数”仍保留固定前缀整理，无法强制关闭服务商自身的隐式缓存。沿用原配置时也保留隐式请求和用量统计。
短前缀是否达到缓存门槛由上游判断，不为缓存填充无用输入。
缓存参数被 400 或 422 拒绝时，同一次调用最多退回一次普通请求，随后对同一配置停用显式标记 24 小时。
认证失败、限流、超时和服务端错误不会通过此回退绕过。

service.py --status 的 comparison_cache 字段提供本机最近 30 天的比对用量汇总。
输入、缓存读取、缓存创建、未缓存输入和输出 Token 分开统计，缓存创建不会记成读取命中。
兼容 OpenAI、DeepSeek 及转接接口的 Anthropic 风格用量字段，并正确累计不包含在原生 input_tokens 中的缓存输入。
上游未报告完整用量时，命中率为 null，避免把未知统计当成零。
统计只保存配置指纹、日期、计数和耗时，不保存偏好正文、请求、响应、密钥或接口地址。
本地统计失败不会中断比对，已成功处理的业务结果也不会作为提示词缓存重复生成。

事实层发现候选时，只检查该引用所含的条件，避免同一长段落中不相关的条件串到其他偏好。
此阶段的结果固定为未核验候选，后续仍须通过用户原话的完整条件校验才能生效。
模型改写事实引用时，最多追加一次仅修复引用的请求，保留全部候选正文和编号，
返回的每一处引用仍须在对应原文中逐字找到。修复无效时继续保留失败状态，不丢弃候选来伪造完成。

个人偏好提取和语义比对沿用主页中选定的偏好模型。Qwen 调用显式传递
enable_thinking=false，保持偏好链路原有的关闭思考意图。偏好调用的 socket 超时为 60 秒，
其他用途的模型选择和调用参数保持不变。

普通超时、网络错误、HTTP 错误和输出校验失败仅推迟当前任务，保留加密任务与尝试次数。
未尝试任务优先处理，到期的失败任务单独重试。真实限流、认证失败和凭据缺失继续应用服务级等待，
并保留上游提供的重试时间。升级时仅解除已明确记录为旧传输错误的全局等待，未知等待与限流保护保持原样。

错误诊断记录固定的错误类别、请求阶段和 HTTP 状态码，不保存原始异常、请求正文或密钥。
网页区分任务超时重试和上游限流，所有剩余任务都在等待时显示最早重试时间。
修改网页脚本后可运行 web-ui/manual_extract.py 更新两处偏好视图及 Next 页面缓存中的资源引用。

相关隔离测试可在仓库根目录运行。

~~~powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s personal_prefs
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s web-ui/qa -p test_preference_transport.py
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s web-ui/qa -p test_manual_extract.py
node web-ui/qa/manual_extract_test.cjs
~~~

## 数据与隐私

个人偏好队列对同类内容校验失败累计连续 3 次后，保留加密任务并转入待检查。
历史上已反复校验失败的任务也会保留待检查，不会因升级清空或标为成功。
网页展示待检查数量、固定枚举的校验原因和单独重试按钮。每次人工重试只释放该任务的一次内容校验尝试，
仍未通过就返回待检查。来源逐字匹配、暂停、取消、真实限流和认证保护保持生效。
安装已有手动提取补丁后，可运行 web-ui/review_tasks.py 应用这项界面与私有接口更新。

此仓库只包含自定义源码、必要资源和测试样例。请将模型密钥、本机配置、记忆数据库、日志和备份留在仓库之外。运行本地服务时，所选模型提供商仍可能接收检索文本和摘要。启用自动记忆前请检查数据处理设置。
