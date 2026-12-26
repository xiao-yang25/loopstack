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

## 命令行代理

`workflow-api` 继承调用进程的代理变量。未设置有效的 HTTPS 代理时直连。先按[命令行网络](../core/engineering.md#command-line-network)核对授权与本机路由。两家服务都支持以下方式，示例只作用于单次命令。

当策略要求并允许 DeepSeek 直连时，用小写 `no_proxy` 指定目标主机。即使父进程同时设置了大小写代理变量和其他例外列表，当前命令也会直连。保留原参数与标准输入，不修改父进程或其他服务的设置。

```sh
no_proxy=api.deepseek.com workflow-api deepseek < prompt.txt
```

当策略要求使用代理时，确认目标没有命中 `no_proxy` 或 `NO_PROXY`。将下例地址替换为获准的 HTTP 代理。强制代理环境不得改用直连。

```sh
https_proxy=http://proxy.example.org:8080 workflow-api openai < prompt.txt
```

- 两家服务沿用同一规则。`NO_PROXY` 支持逗号分隔的域名后缀、主机名、可选的 `:443` 和单独的 `*`。小写变量 `https_proxy`、`no_proxy` 优先，空值清除对应设置。仅设置 `HTTP_PROXY`、`ALL_PROXY` 或系统代理无效。
- 支持无认证的 `http://主机[:端口]`，默认端口 80。客户端通过 CONNECT 建立隧道，随后与目标服务建立 TLS 连接并校验证书，再发送请求。代理能看到目标域名和端口。不要在代理地址或 `api.env` 中写代理凭据。
- 不支持 SOCKS、到代理的 HTTPS 连接或带认证的地址。代理格式无效时报告 `invalid_proxy`，连接失败时报告 `transport_error`。客户端不会自动改走直连或重试。超时后先确认请求是否已处理，避免重复计费。
