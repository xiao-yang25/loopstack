# Install CodeLoop

**English** · [简体中文](installation.md) · [LoopStack](../README.md)

For a single task, you can [try the retry example](../loops/codeloop/examples/existing-project/README.md#retry-example) directly from a checkout. Install CodeLoop if you want your host to find the instructions in future sessions.

Use a trusted checkout on macOS or Linux. Run every command from its root, where `install.py` lives. Keep the checkout for upgrades and removal.

```sh
python3 --version
```

Use Python 3.11 or later. The installer works offline. It does not start a model, schedule jobs, or change credentials.

## Choose where the instructions apply

| Scope | Installed files | Host entry file |
| --- | --- | --- |
| Personal | `~/.loopstack/current/` | `~/.codex/AGENTS.md` for Codex or `~/.gemini/AGENTS.md` for Antigravity |
| Project | `.loopstack/current/` in the project | `AGENTS.md` at the project root |

The installer adds a link to the CodeLoop adapter in a marked section of the host entry file. It preserves text outside that section. For example, a personal Codex installation links `~/.codex/AGENTS.md` to `~/.loopstack/current/adapters/codex/AGENTS.md`.

Choose `--host codex`, `--host antigravity`, or `--host all` for both. Follow one of the two paths below. The installer prints messages in Chinese. Look for `预演通过` (preview passed), `安装完成` (installation complete), and `检查通过` (check passed).

### Personal installation

Preview what will change for your account.

```sh
python3 -B install.py --host codex --dry-run
```

If the preview passes and the paths match your intended scope, use the same host selection to install.

```sh
python3 -B install.py --host codex
python3 -B install.py --check
```

### Project installation

Replace `../my-project` with an existing project directory. **Include the same project path on every command.** Omitting it selects your personal installation.

```sh
python3 -B install.py --host codex --project ../my-project --dry-run
```

After `预演通过`, confirm that the preview lists the project's `AGENTS.md` and installation directory before continuing.

```sh
python3 -B install.py --host codex --project ../my-project
python3 -B install.py --check --project ../my-project
```

## Verify the result

`检查通过` means the installed files and managed references match the local manifest. To verify that your host follows the link, start a new session in the project you selected, or in any project for a personal installation. Ask the agent which CodeLoop adapter it loaded and where it found it. Compare the path with the link in the host entry file, then try the [read-only debugging prompt](../loops/codeloop/README.md#investigate-a-bug-in-your-own-project).

## Upgrade or remove

Run these previews from the checkout you intend to use. For a project, append the original `--project ../my-project` argument to each command.

```sh
python3 -B install.py --upgrade --dry-run
python3 -B install.py --uninstall --dry-run
```

To apply one operation, repeat **only that command** without `--dry-run`. After an upgrade, run `--check` in the same scope. To change hosts, uninstall first and then install with the new host selection.

If the installer reports a conflict, save your edits before restoring any managed files. The [detailed guide in Chinese](../loops/codeloop/docs/installation.md) covers personal preferences, migration, and rollback.
