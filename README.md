# LoopStack

**English** · [简体中文](README.zh-CN.md)

LoopStack provides [CodeLoop](loops/codeloop/README.md#english-quick-start), an engineering workflow for Codex and Antigravity. It guides agents through implementation, debugging, independent review, and handoff. You set the scope and decide what evidence is enough to accept a change.

```sh
git clone https://github.com/xiao-yang25/loopstack.git
cd loopstack
```

## Try a debugging task without installing

An order request times out. The client retries. The warehouse team reports that the system deducted stock twice for the same order. The client logs show two attempts. What would prove that the server processed both?

1. Open a local copy of LoopStack in Codex or Antigravity.
2. Copy the [retry example and prompt](loops/codeloop/examples/existing-project/README.md#retry-example) into a new session. The prompt uses the Codex adapter by default. For Antigravity, change the path on the first line as shown in the example.
3. Check whether the agent can identify the client bug, explain what the logs leave open, and propose an offline test.

The agent instructions are in Chinese. The example asks for an English response.

## Preview an installation

On macOS or Linux, run this from the repository root with Python 3.11 or later. Use `codex` or `antigravity` in place of `all` to select one host.

```sh
python3 -B install.py --host all --dry-run
```

The installer prints messages in Chinese. Look for `预演通过` (preview passed) and review the paths. Then follow the [installation guide](docs/installation.en.md) to install for your account or a single project.

CodeLoop is the only module in this release. WorkLoop and WriteLoop are excluded from installation and verification.

Further reading in Chinese · [Architecture](docs/architecture.md) · [CodeLoop guides](loops/codeloop/docs/README.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)
