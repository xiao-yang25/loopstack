# workflow-api 使用指南

[文档导航](README.md) · [CodeLoop 首页](../README.md)

在 LoopStack 检出根目录运行下列安装命令。

## 调用与回执

```mermaid
flowchart TD
    A["Root 或 Worker 识别独立子任务"] --> B{"接收方、用途和材料已获授权？"}
    B -->|否| C["不外发，说明授权缺口"]
    B -->|是| D["通过标准输入传入最小任务材料"]
    D --> E["workflow-api 读取本机对应凭据"]
    E -->|配置有效| F["请求选定的 API 服务"]
    E -->|配置错误| X["本地失败，未发送请求"]
    F --> G["返回结果或错误回执"]
    G --> H["调用方核实状态、用量和产物"]
```

一次批处理可以产生多条回执。服务响应成功和产物通过验收是两个判断。如何核对调用归属见[回执统计](statistics.md#可选的-api-回执统计)。

## 启用命令行入口

[客户端](../tools/workflow_api.py)随发行版提供。个人安装默认不创建命令，不读取或迁移密钥。要新装并启用入口，使用 `python3 install.py --host all --with-api`。已有个人安装可这样升级。

```sh
python3 install.py --upgrade --with-api --dry-run
python3 install.py --upgrade --with-api
python3 install.py --check
```

启动器位于 `~/.local/bin/workflow-api`，绑定个人安装目录，使用安装时的 Python 3.11+ 解释器和隔离模式。确保该目录在宿主 PATH 中。项目安装不能创建个人命令。遇到已有同名文件或软链接会停止，先核对归属并在获准后另存原入口。普通升级保留启用状态。

对当前服务优先读取进程环境变量 `OPENAI_API_KEY` 或 `DEEPSEEK_API_KEY`。变量未设置时只查 `~/.loopstack/local/api.env`。设为空值时直接报错。可在私有目录中按[空白模板](../templates/api.env.example)填写所需项，每行一个 `名称=值`，不加引号或 `export`。允许空行和整行注释。目录 `local/` 和文件须归本人所有，权限分别为 `700` 和 `600`，不接受链接、重复键和未知键。不要填写发行模板、提交个人文件或通过命令参数传入密钥。

沿用[项目 API 分派](../core/agent_selection.md#项目-api-分派)和[模型设置](../adapters/codex/model_profiles.md#项目直接调用-api)。授权后将任务文本从标准输入交给 `workflow-api openai` 或 `workflow-api deepseek`。可选参数为 `--model`、`--effort`、`--max-tokens`、`--timeout` 和 `--jsonl`。单次输出 JSON 回执。批量按行串行读取含 `id` 和 `prompt` 的 JSON，保留行号和有效请求标识，任一失败则退出码非零。真实请求可能计费，安装和检查均不发请求。

回退到不支持此入口的旧版前，先用支持该入口的安装器执行 `python3 install.py --upgrade --without-api`，再按原方式回退。直接卸载也会移除已登记且未改动的命令。个人凭据和自行备份的旧入口保留，原入口需自行恢复。
