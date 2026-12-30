# 升级已安装的 Codex 个人偏好

这个可选组件适用于已有两条个人偏好钩子、带 `adaptive.py` 的指定本机版本。它为 Codex 添加运行记录、候选进度、场景别名、技术偏好、仅本机选项和网页编辑版本检查。它沿用现有主会话校验与语义模型，保留原有的项目记忆插件、Codex 配置和钩子命令。DSH 安装器不会自动运行此升级。

## 使用前

- 使用带 Tk 和原有模型依赖的 Python 3.11 或以上版本。请先关闭旧的个人偏好管理器，避开正在保存偏好的时段。
- `--root` 指向现有的 `personal_prefs` 目录，内含 `hook.py`、`prefs.py` 和 `project.py`。工具逐一核对旧版和更新文件的 SHA-256，遇到不同基线或本地修改会保留原文件并退出。空目录或只有官方插件的系统不适用。
- 请在开始前另行备份 `~/.hindsight/personal-prefs/codex/preferences.sqlite3`。应使用 SQLite 在线备份功能，或在相关写入全部停止后保存数据库及相关日志文件。备份应放在私有目录并留在本机。

## 检查与升级

在仓库根目录的 PowerShell 中设置变量。将示例路径改为实际路径，先检查基线，确认支持该版本再运行升级。

```powershell
$codexDir = 'C:\path\to\personal_prefs'
$codexPython = 'C:\path\to\python.exe'
& $codexPython -I -B -X utf8 .\codex_support\upgrade.py check --root $codexDir
& $codexPython -I -B -X utf8 .\codex_support\upgrade.py apply --root $codexDir
& $codexPython -I -B -X utf8 .\codex_support\upgrade.py check --root $codexDir
```

升级器将原始文件保存在目标下的 `.codex-preferences-v3-backup/`，写入 `updates/` 的实现和 `checks/` 的配套测试。升级成功后重复运行会报告 0 个待更新文件。已有的 Codex 主会话继续使用原钩子路径，每次执行读取新代码。可以从开始菜单重开「Codex 个人偏好」。如需直接在网页审核和编辑，请按[控制台说明](../dashboard/README.md)同时连接此目录和对应解释器。

首次访问新版存储时，偏好数据库会增加仅本机标记表并升级到结构版本 2。候选进度、手动确认、暂停状态和待同步项均保留。运行记录保存在数据库旁的 `activity.jsonl` 中，最多 64 KiB，仅包含时间、事件、结果、预设原因码和耗时。更新前的事件不会补录。

### 关于隔离和同步

个人偏好仅在 Codex 项目间使用。网页和桌面共用本地数据库与 `personal-preferences` 镜像库。只有允许同步的生效条目会写到 Hindsight，向量化可能使用外部服务。改为「仅本机使用」后，会排队撤下已同步的旧内容。这些条目仍可能进入 Codex 模型上下文。偏好不能替代操作授权。

### 撤销

先停止控制台和相关偏好读写，另存当前数据库，再运行下面的源码恢复命令。若已发生数据库迁移，**还需要配套恢复升级前的数据库** 才能启动旧版。恢复旧快照会丢失升级后的本地更新，请先妥善保留并核对差异。

```powershell
& $codexPython -I -B -X utf8 .\codex_support\upgrade.py restore --root $codexDir
```

工具只还原它管理的源码和测试。原模型、钩子注册与 Hindsight 内已同步的文档均保持原样。恢复控制台请分别使用网页补丁及本机接口的 `restore` 命令。
