# 参与 LoopStack

工程规范、工具和评测以 [CodeLoop 贡献指南](loops/codeloop/CONTRIBUTING.md) 为准。安装相关测试放在根目录。

在独立检出中将 HOME、TMPDIR、TEST_TMPDIR 设为可写的隔离目录，用 Python 3.11+ 从仓库根分别运行三组检查。

```sh
python3 -B -m unittest discover -s tests
(cd loops/codeloop && python3 -B -m unittest discover -s tests)
(cd loops/codeloop && python3 -B -m unittest discover -s evals)
```

检查发现数量和跳过原因。跨模块变更要说明兼容范围、失败恢复和未验证项。用合成示例复现问题，提交前排除个人数据和生成物。
