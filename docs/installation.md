# 安装 CodeLoop

[English](installation.en.md) · **简体中文**

从可信的 LoopStack 仓库根目录运行命令。安装器支持 macOS 和 Linux，需要 Python 3.11 或更高版本。先用 `python3 --version` 核对解释器。以下示例以个人安装为例。

```sh
python3 -B install.py --host codex --dry-run
```

核对预览列出的路径，确认无冲突后再安装并检查。

```sh
python3 -B install.py --host codex
python3 -B install.py --check
```

- `--host` 可选 `codex`、`antigravity` 或 `all`。省略 `--loop`、使用 `--loop codeloop` 或 `--loop all` 当前都只安装 CodeLoop。
- 只接入已有项目时，**每条命令都加上同一个 `--project <项目目录>`**。项目入口使用相对路径。省略该参数时操作个人环境。
- 个人安装可按需启用 [workflow-api](../loops/codeloop/docs/api.md) 或 [workflow-review](../loops/codeloop/docs/review-cli.md)。如已登记的解释器失效，用可信的新解释器运行 `"/绝对路径/python3" -B install.py --repair-python "/绝对路径/python3"`，再执行检查。
- 升级使用 `--upgrade`，卸载使用 `--uninstall`，可先加 `--dry-run`。检查、升级和修复沿用已登记范围。切换宿主前先卸载原安装。

安装器不联网，不启动模型或后台任务。受管路径、个人偏好与回退步骤见[安装与升级](../loops/codeloop/docs/installation.md)。
