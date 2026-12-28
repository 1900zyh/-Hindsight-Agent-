# 本地中文语义模型

模型使用 Xenova 对 BAAI/bge-small-zh-v1.5 的 ONNX 量化转换版。以下文件直接来自固定版本的 Hugging Face 仓库。运行时只读取本地文件。

- [Xenova/bge-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)，提交 75c43b069aac4d136ba6bc1122f995fedcfd2781。
- [原模型 BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5/blob/7999e1d3359715c523056ef9478215996d62a620/README.md) 的模型卡声明 MIT 许可。Xenova 的模型卡注明了原模型，未另列许可。
- [LICENSE.txt](LICENSE.txt) 保存了原模型卡所链接的 [FlagEmbedding 仓库许可文本](https://github.com/FlagOpen/FlagEmbedding/blob/master/LICENSE)。

| 仓库文件 | 本地文件 | 字节 | SHA-256 |
|---|---|---:|---|
| onnx/model_quantized.onnx | model_quantized.onnx | 24010842 | 15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc |
| tokenizer.json | tokenizer.json | 439125 | 48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26 |

模型权重已按仓库 LFS SHA-256 校验。分词器的 Git blob 为 cdb3043fc938fc918c06e66cf704c2ba58f88747，已与转换版和原始仓库比对。运行时用上表的 SHA-256 复核两个文件。
