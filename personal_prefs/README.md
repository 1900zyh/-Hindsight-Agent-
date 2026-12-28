# Codex 跨项目个人偏好

这个可选组件让本机 Codex 的不同项目共享通用偏好。各项目的代码、聊天和项目记忆保持独立。识别器只输出预设短句，候选和项目计数保存在本机。只有已生效的短句和场景会同步至 Hindsight 的专用库。

## 运行和测试

使用 Windows、Python 3.11 及带 Tk 的标准库。从仓库根目录运行以下命令。

~~~powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s personal_prefs
.\.venv\Scripts\pythonw.exe -I -B -X utf8 personal_prefs\manager.py
~~~

规则识别不需要下载模型。管理器可以新增、确认、修改、移除偏好，或暂停自动学习和应用。同步使用本机 8888 端口的 Hindsight 服务。首次同步可以创建专用库。已存在的同名库必须带有此组件的归属标记，否则同步会停止。同步失败会保留本地记录，稍后可以在管理器中重试。

## 接入 Codex

在 Codex 的 UserPromptSubmit 和 Stop 两个事件中分别追加同一条命令，保留已有的钩子。替换示例安装路径。使用 PowerShell 时，命令如下。

~~~powershell
& 'C:/example/Hindsight/.venv/Scripts/python.exe' -I -B -X utf8 'C:/example/Hindsight/personal_prefs/hook.py' codex
~~~

只在核对过脚本和路径后启用相应钩子。两次事件需要相同的会话编号和回合编号。组件只读核对本机 Codex 登记表中的来源和记录路径，不打开聊天记录。登记表结构不兼容、来源不明或会话属于子智能体时跳过。若自动化消息缺少来源标记，系统可能将其视为直接输入。

## 怎样识别交付偏好

- 提问时按场景选取生效项，并对用户输入做本地识别。回答结束后才更新记录。普通喜好需要三个不同项目提供相同证据，或由用户手动确认。明确的长期要求可直接生效。
- 例如「今后每个项目交付后自动推送至 GitHub」会记录一条通用交付偏好。「以后每个项目都不自动推送到 GitHub」会更正对应的自动学习项。手动确认的条目须在管理器中修改。
- GitHub 规则需要完整的跨项目陈述。指定仓库、一次性上传、转述和附带其他操作的请求不会触发这条规则。它不调用 Git，也不更改权限或全局规则。偏好只供参考，实际操作以当前有效指令为准。

## 语义模型和数据范围

可选语义识别使用 numpy、onnxruntime、tokenizers。按照 [模型来源和校验值](model/SOURCE.md) 从固定版本获取 onnx/model_quantized.onnx 和 tokenizer.json，将两个文件直接放入 personal_prefs/model 目录。缺少模型时测试会跳过模型套件，钩子仍能应用已有偏好和规则。GitHub 交付偏好只由整句规则识别。

本机数据保存在 ~/.hindsight/personal-prefs/codex/preferences.sqlite3，包含明文偏好和待同步队列。专用库的标识为 personal-preferences。Hindsight 的向量化服务可能向外部提供商发送已确认的偏好，请避免填写私人资料、凭据和路径。客户端隔离无法限制其他程序访问本机文件或 API。
