# 网页控制台

## 按用途切换 LLM

主页顶部的「LLM 设置」集中管理四种用途。记忆提取、心智模型和反思的选择对所有现有项目和以后新增的项目统一生效，包含 Codex、DSH 和其他项目。Codex 个人偏好仍单独选择，DSH 个人偏好保持原样。项目详情页不再提供模型切换入口。

界面左侧用四张用途卡片显示选择与生效范围，右侧集中展示模型库、接口详情和连接测试。底部固定一个「保存设置」按钮，一次原子保存四项选择。选择模型只修改草稿，关闭或重新加载时会提示未保存内容。添加模型使用独立表单，失败时保留输入并显示原因，从用途下拉框添加后会选入该用途，仍需保存全局设置才生效。

添加模型时先填写接口基础地址和凭据，再点击「获取模型列表」。后台用相同凭据读取该地址下的 GET /models，解析 data[].id，在「模型名称」中提供搜索选择、方向键导航和回车确认。选择后会为尚未填写的显示名称填入模型 ID，已有显示名称保持不变。模型名称也可以直接手动填写。获取操作不创建模型、不保存草稿密钥、不更改已生效设置，也不调用推理接口。

更改地址、凭据来源或密钥后会清空旧列表，需要重新获取。列表去重排序，只返回模型 ID，上游错误正文不会传到网页。空列表、认证错误、限流、超时和不支持列表接口分别显示提示，并保留表单内容。上游分页或超大列表会明确提示列表未完整，仍可手动填写其他 ID。列表出现的模型仍需另行确认调用权限和 Chat Completions 兼容性。

补丁同步更新预渲染模板与正在使用的 Next.js 路由缓存，避免首页继续引用旧版导航脚本。仅界面更新时可单独重启网页进程。此次全局配置升级还需正常重启一次 API 以加载新版路由，使用现有管理器的优雅停止通道，保留数据库。浏览器回归同时验证主页直接打开、刷新、项目页无入口，以及两个桌面分辨率和深色主题。

- 初次安装全部沿用原配置，不改模型、不重跑记忆、不自动测试远程接口。
- 选择模型后点击底部「保存设置」，后续调用读取新配置。已发出的调用继续完成。当前任务的后续模型调用也会读取新选择。
- 选择「沿用原配置」并保存可以恢复原有模型。原项目提取主备路由只在显式覆盖时被替代。
- 提供三个预设模型，也可以添加支持 Chat Completions 的 OpenAI 兼容模型。支持 HTTPS 服务，以及使用 HTTP 的本机接口。
- 复用智谱或硅基流动凭据时，只能使用该凭据原有的基础地址。其他服务应选择新 API Key，密钥写入 Windows 凭据管理器，配置文件和网页响应不保存或回显密钥。本机无密钥接口仅限回环地址。
- 新密钥写入后会立即回读验证，凭据读写失败会返回凭据错误。Windows 回归测试使用随机临时密钥，完成后删除测试凭据，覆盖与网页后台一致的隔离进程环境。修复此添加流程时可以热更新本机 Python 模块，保留正在填写的表单与网页会话。
- 显式选择的模型使用 4096 tokens 的单次输出上限，避免较小模型收到原服务的大输出预算。沿用原配置时保持原输出预算。
- 测试连接只发送固定短句，不写入记忆，可能产生少量供应商费用。测试成功仅说明接口返回有效响应，不能代替提取质量或工具调用兼容性验证。

配置保存在应用的 run/llm-settings.json，通过版本号避免两个页面相互覆盖。版本 2 使用 project_models 保存三项全局项目选择。旧配置中每个用途只有一种已保存模型时会保留模型并迁为全局设置，模型库、密钥引用和个人偏好选择保持不变。若旧项目之间存在不同选择，会保留差异直到用户显式保存统一模型。旧版单项目客户端不能写入全局设置。

项目模型切换使用 Hindsight 1.4.1 的 LLMRequestExtension，根据实际操作选择对应的全局模型，个人偏好记忆库不受项目模型覆盖。心智模型包含完整刷新、预览和增量操作。嵌入、重排、观察合并、附件视觉模型和 DSH 偏好不在本功能范围内。

### 安装与验证

先更新本仓库源码，确保正在使用的控制台已经包含中文和本机个人偏好接口。下面的路径参数指向实际安装目录，源码可以位于另一个目录。安装前应备份计划更新的应用文件与网页资源，并在独立副本验证。

~~~powershell
$app = 'C:/Hindsight'
py -3.11 -I -B -X utf8 web-ui/install_llm_runtime.py --app-root $app --dry-run
py -3.11 -I -B -X utf8 web-ui/llm_settings.py --app-root $app --web-root "$app/web-ui" --dry-run
py -3.11 -I -B -X utf8 web-ui/install_llm_runtime.py --app-root $app
py -3.11 -I -B -X utf8 web-ui/llm_settings.py --app-root $app --web-root "$app/web-ui" --python "$app/.venv/Scripts/python.exe"
~~~

首次安装后，等待现有任务结束，通过现有管理器正常重启记忆 API、网页服务和 Codex 个人偏好后台。不要另开第二个数据库进程。后续在网页保存模型选择无需重启。安装器保留既有项目路由和其他网页补丁，生成新的缓存资源名称，并核对更新前后的文件摘要。更新控制台基础包后需要重新适配。

~~~powershell
..venv/Scripts/python.exe -I -B -X utf8 web-ui/qa/test_llm_settings.py
node --test web-ui/qa/llm_api_test.cjs
node --test web-ui/qa/llm_models_api_test.cjs
..venv/Scripts/python.exe -I -B -X utf8 web-ui/qa/test_model_discovery.py
~~~

浏览器回归位于 qa/llm_settings_browser.cjs。设置 HS_WEB_ROOT 为控制台安装目录、HS_PYTHON 为 Python 解释器路径，使用已安装 Playwright 的 Node 环境运行。HS_NODE_MODULES 可指定已有的 Node 模块目录。所有 API 请求被合成响应拦截，不会更改真实记忆和配置，也不调用真实模型。

基础界面的构建和启动步骤见[项目说明](../README.md#在本机运行)。已经接入个人偏好的中文控制台可以单独检查下面的 DSH 修复，无需重新构建界面。

## 一键刷新全部心智模型

在「页面 → 心智模型」中，搜索栏旁新增「刷新全部」按钮，列表和仪表盘视图都可使用。范围为当前记忆库内的全部心智模型，包含被搜索、标签筛选或「隐藏页面」开关遮住的模型。按钮不会触发其他记忆库的刷新。

- 分页读取完整列表，复用每个模型的现有刷新模式。不会修改触发器、定时配置或事实提取模型。
- 最多同时发出两个接口请求，先提交全部刷新，再查看后台进度。已有运行中的任务会沿用对应操作编号。
- 只有后台操作确认完成才计入「已完成」。失败项可单独重试。提交回执不明确时显示「继续查看进度」，核对后再更新，避免重复提交。
- 已提交的任务可在后台继续执行。等待超过十分钟或多次读取失败时，可再次查看进度。刷新浏览器会清除本页进度计数，后台任务不受影响。
- 刷新可能调用已配置的模型服务并产生费用，效果和逐个点击模型的刷新相同。

适配 Hindsight Control Plane 1.4.1 的原版及本项目当前中文定制版。先在独立副本中预览、测试，部署前备份网页资源。仅需重启网页进程，记忆 API 和数据库可以保持运行。

~~~powershell
py -3.11 -B .\web-ui\refresh_all.py --dry-run
py -3.11 -B .\web-ui\refresh_all.py
node --test .\web-ui\qa\refresh_all_test.cjs
~~~

浏览器回归使用合成模型和拦截的接口，不会刷新真实记忆。设置 HS_PORT 为隔离预览端口，使用安装了 Playwright 与 Chrome 的 Python 运行 web-ui/qa/refresh_all_browser.py。部署工具会核对资源校验值、更新缓存文件名，遇到不匹配版本时停止写入。与已有时间显示补丁、个人偏好页面共同保留。

## DSH 个人偏好显示「本机状态暂不可用」

DSH Desktop 保存配置时可能把较长的插件路径折成多行。旧版读取器即使已经解析出正确路径，也会拒绝这条配置，导致状态和列表加载失败。[修复工具](repair_dsh_status.py)允许带引号的 YAML 路径正常续行，仍会拒绝重复注册、控制字符和相对路径。配置无法确认时，网页接口返回 `unavailable`，不会猜测应该使用哪个版本的插件。

此工具适用于 **Hindsight 1.4.1 独立控制台中已安装的个人偏好 v3 本机接口**。它只更新已知版本，无法为全新控制台安装 DSH 插件或管理页。

### 检查与修复

在本仓库根目录打开 PowerShell。将 `$web` 改为实际运行的控制台目录，其中应有 `node_modules/@vectorize-io/hindsight-control-plane/standalone/local-preferences/`。更新工具仅使用 Python 3.11 或以上版本的标准库。

~~~powershell
$web = '.\web-ui'
py -3.11 -I -B -X utf8 .\web-ui\repair_dsh_status.py check --web-root $web
~~~

- 出现「已包含修复」时无需操作。若状态仍不可用，请检查 DSH 插件是否已注册、配置是否重复，以及控制台使用的 Python 环境能否加载 PyYAML。
- 提示版本或清单不匹配时，请先确认路径和安装版本。工具会保留现有文件。
- 提示「可修复」时，等正在进行的偏好保存和升级结束，执行以下命令。第二次检查应显示「已包含修复」。刷新网页，打开 DSH 个人偏好，检查状态和列表能否加载。

~~~powershell
py -3.11 -I -B -X utf8 .\web-ui\repair_dsh_status.py apply --web-root $web
py -3.11 -I -B -X utf8 .\web-ui\repair_dsh_status.py check --web-root $web
~~~

网页更新只涉及 `registration.py`、`worker.py` 和 `install.json`。工具核对更新前后的 SHA-256，保留连接配置，不改动 DSH 配置、对话或偏好数据库。需要回退时，把 `apply` 换成 `restore` 即可恢复到受支持的旧版本。

### 可选的扩展源码更新

如果以后还要从已有的 DSH 个人偏好扩展源码重新安装接口，请同时更新该源码，防止重新安装时覆盖网页修复。`--source-root` 指向包含 `registration.py` 和 `dashboard/worker.py` 的扩展目录。先运行检查，确认需要更新后再执行第二条命令。

~~~powershell
$source = 'C:\path\to\hindsight-dsh-preferences'
py -3.11 -I -B -X utf8 .\web-ui\repair_dsh_status.py check --source-root $source
py -3.11 -I -B -X utf8 .\web-ui\repair_dsh_status.py apply --source-root $source
~~~

### 回归测试

[测试](qa/test_repair_dsh_status.py)使用临时目录和模拟配置。使用装有 PyYAML 6 的解释器在仓库根目录运行，无需启动 DSH 或 Hindsight。

~~~powershell
py -3.11 -I -B -X utf8 .\web-ui\qa\test_repair_dsh_status.py
~~~

## 个人偏好大模型事件兼容

启用 Codex 大模型偏好识别后，运行状态可能包含 learn 事件。旧版网页会拒绝这一新事件，导致首页和详情页显示本机状态不可用，即使后台接口仍正常返回。

完成现有网页构建及其他补丁后，运行下列命令更新首页与详情页的事件校验。更新会生成新的缓存资源地址，保留原资源，并校验更新前后的文件摘要。请只重启网页服务，记忆 API 和数据库可以继续运行。

~~~powershell
.\.venv\Scripts\python.exe -I -B -X utf8 web-ui/preference_events.py --dry-run
.\.venv\Scripts\python.exe -I -B -X utf8 web-ui/preference_events.py
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s web-ui/qa -p test_preference_events.py
~~~

补丁同时兼容 Codex 与 DSH 的既有事件，并继续拒绝未知事件。重新构建控制台或重新应用其他前端补丁后，请再次运行该兼容补丁。校验通过后刷新浏览器页面即可读取新资源。

## 手动开始提取个人偏好

为 Codex 首页个人偏好卡片和详情页添加“开始提取”，同时显示本次任务的检查、提取、限流等待和完成状态，以及待处理、已处理、新增候选和生效数量。DSH 不显示该按钮，也不能调用该操作。

使用更新后的 personal_prefs 模块，在其余网页补丁之后应用以下补丁。首次调用仅写入本机任务请求并唤醒原有后台，模型处理在后台执行。连续点击合并为同一任务，限流冷却保持不变，未变化事实不会重复入队。暂停状态需要先恢复学习。

~~~powershell
.\.venv\Scripts\python.exe -I -B -X utf8 web-ui/manual_extract.py --dry-run
.\.venv\Scripts\python.exe -I -B -X utf8 web-ui/manual_extract.py
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s web-ui/qa -p test_manual_extract.py
node web-ui/qa/manual_extract_test.cjs
~~~

随后仅重启网页进程和个人偏好后台，不需要重启项目记忆 API 或数据库。补丁校验前端和私有接口文件摘要，更新内容哈希资源名、引用和安装清单，保留原资源。重建或重新应用其他前端补丁后，再应用此补丁。

按钮每三秒刷新安全的汇总状态，不返回来源会话、路径或凭据。真实接口沿用本机回环、同源和 CSRF 校验。任务完成后的统计会保留至下次手动开始，新增数量仅统计本次任务关联的偏好变化，不包括无关的人工编辑。

## 全站界面与简体中文补译

全站主题、导航、弹窗及残留英文补译见 [安装与验收说明](SITE-DESIGN.md)。本补丁仅更新静态界面，可在运行中的网页服务应用，记忆接口、数据库和其他对话修改的后端保持原样。
