# 网页控制台

基础界面的构建和启动步骤见[项目说明](../README.md#在本机运行)。已经接入个人偏好的中文控制台可以单独检查下面的 DSH 修复，无需重新构建界面。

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
