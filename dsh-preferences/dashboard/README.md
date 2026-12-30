# 本机个人偏好控制台

在「记忆库」中选择 Codex 或 DSH，点击个人偏好卡片右侧箭头或「管理偏好」即可进入对应的管理页。也可以从顶部的记忆库选择器切换。电脑端宽度至少 960 像素时，个人库的首页会显示管理工具。窄窗口和其他项目保留原记忆库视图。

| 功能 | 在哪里操作 |
| --- | --- |
| 查看已生效、候选、待同步及最近事件 | 首页卡片和详情页。卡片右上角的 Hindsight 计数仅表示服务端记忆数量。 |
| 查看和确认候选 | 「候选」→「审核候选」。查看识别原因和项目进度，必要时修改内容，再点「确认并保存」。 |
| 新增或更新 | 点「新增偏好」或条目旁的「编辑」，填写场景和单行偏好。别名可用竖线分隔。 |
| 删除 | 点击该条的「删除」，核对内容后点「确认删除」。取消不会写入。 |
| 仅本机使用 | 在编辑框里勾选。已同步的旧文档会排队撤下，修改后的文字不向 Hindsight 同步。 |
| 查最近事件 | 切到「运行记录」，最多显示 20 条，包括结果、预设原因和耗时。旧版事件不会补录。 |
| 调整学习和同步 | 「暂停学习」同时暂停应用，保留已保存的数据。同步失败时点「立即同步」重试。 |
| 查看原始记忆库 | 点「查看 Hindsight 记忆」或使用侧栏。可从上方「返回个人偏好管理」回到编辑页。 |

## 适用范围

只支持**已中文化、带 Codex 个人偏好分组的特定 Hindsight 1.4.1 独立控制台构建**，以及基于它安装过 v1、v2、v3 偏好补丁的版本。程序核对构建清单、原始脚本、引用数量及输出 SHA-256。未匹配的前端可继续使用原桌面管理器。

已安装 v3 的控制台只需更新顶栏。停止管理网页后，依次执行下文的 `patch.py check`、`patch.py apply` 和 `patch.py check`，保留原有本机接口配置。更新后，首页和详情页的 GitHub 按钮会在新标签页打开[公开主仓库](https://github.com/1900zyh/-Hindsight-Agent-)。

| 智能体 | 个人库 ID | 本机模块 |
| --- | --- | --- |
| Codex | `personal-preferences` | 已完成[兼容升级](../codex_support/README.md)的 `personal_prefs` 目录和原解释器 |
| DSH | `personal-preferences-dsh` | 已安装当前版本的 Desktop 配置目录和安装插件时使用的 Python |

只启用自己已安装的后端。缺少对应记忆库时，首页不显示该入口。每个后端都读写自己的本机数据库，候选不会进另一个智能体的偏好或记忆库。条目列表只在打开详情页时从本机接口读取。网页保存和删除会检查条目版本。遇到冲突时请先保留编辑内容，取消并刷新，核对最新数据再操作。

## 安装

先按仓库根目录的说明安装或更新 DSH。Codex 可单独升级。只在你信任的单用户电脑上使用，控制台须绑定本机回环地址。供多人访问的服务、外网、共享反向代理或静态托管均不适合此管理接口。

在仓库根目录打开 PowerShell。按实际路径修改以下变量。`$web` 要包含 `build.json` 和 `node_modules/@vectorize-io/hindsight-control-plane/standalone/`。如果仅接入 DSH，可略过加入 Codex 参数的那一行。仅接入 Codex 时可把 `$connections` 初始值改成 `@()`，并将 `$python` 换为可运行的 Python 3.11 或更高版本。

```powershell
$python = '.\.venv\Scripts\python.exe'
$web = 'C:\path\to\web-ui'
$dsh = Join-Path $HOME '.dsh\profiles\desktop'
$connections = @('--dsh-profile', $dsh, '--dsh-python', $python)
$connections += @('--codex-dir', 'C:\path\to\personal_prefs', '--codex-python', 'C:\path\to\python.exe')
& $python -I -B -X utf8 .\dashboard\patch.py check --web-root $web
& $python -I -B -X utf8 .\dashboard\connect.py check --web-root $web @connections
```

两项检查通过后，停止管理网页，逐条运行以下命令。可保持 Hindsight 记忆服务和数据库运行。命令失败时请先处理报错或执行下方撤销步骤。

```powershell
& $python -I -B -X utf8 .\dashboard\connect.py apply --web-root $web @connections
& $python -I -B -X utf8 .\dashboard\patch.py apply --web-root $web
& $python -I -B -X utf8 .\dashboard\connect.py check --web-root $web @connections
& $python -I -B -X utf8 .\dashboard\patch.py check --web-root $web
```

确认均显示 0 个待更新文件。若网页有旧的路由缓存，请先在停止状态下将 `standalone/.next/server/route-cache` 改名备份。按原方式启动网页，再强制刷新。若此前启用过 v2 静态摘要，确认 v3 页面正常后可用 `python setup_dsh.py dashboard --disconnect` 停止旧版导出。

- `connect.py` 仅更新此独立控制台内匹配指纹的请求入口，备份为 `standalone/.hindsight-local-preferences-v3.bak`。后端模块和本机配置保存在 `standalone/local-preferences/`。每次应用时指定完整的后端列表。迁移解释器后需重新连接。
- `patch.py` 更新客户端脚本、资源引用、预渲染首页、服务端顶栏和构建清单。原始备份为 `.hindsight-dsh-dashboard-v3.1.zip`，旧版备份保留。网页布局、资源校验和回退独立于后端安装。
- v3 使用同源请求，无需额外端口。仅允许本机直接访问，校验来源、请求类型和按智能体区分的写入令牌，响应禁止缓存。此机制不提供操作系统用户间的访问隔离。能运行本机程序或访问同源页面的程序仍可能看到数据。
- 正文不会写入公开静态资源或运行日志。「仅本机使用」仍会在匹配时进入相应模型上下文。其余已生效偏好会同步至 Hindsight，向量化可能使用外部服务。请勿填写凭据或私人资料。

## 撤销和验证

停止管理网页后，若只想撤销 v3 的顶栏更新，仅执行第一条命令即可保留原有偏好管理功能。若还要卸载本机接口，再执行第二条命令。完成后按原方式启动网页。恢复不会删除任何智能体的偏好或回退数据库结构。若恢复到 v2 还需静态摘要，请按需重新启用原 DSH 导出。

```powershell
& $python -I -B -X utf8 .\dashboard\patch.py restore --web-root $web
& $python -I -B -X utf8 .\dashboard\connect.py restore --web-root $web
```

`python -I -B -X utf8 dashboard/smoke.py --web-root <目录>` 使用原始脚本和临时副本测试升级与回退，需 Node.js。浏览器测试另需 Python Playwright 和 Chrome。设置环境变量 `DSH_UI_TEST_PORT` 为本机管理网页端口，执行 `python -I -B -X utf8 tests/test_dashboard.py`。测试只向该端口读取页面和静态资源，所有 API 请求均由模拟接口处理。
