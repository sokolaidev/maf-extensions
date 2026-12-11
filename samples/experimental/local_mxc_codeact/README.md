# Local MXC with CodeAct

A one-turn Microsoft Agent Framework agent receives three sales rows and a request for total revenue. The LLM writes a pandas program and calls `execute_code`. CodeAct runs that program through a `SandboxRouter` backed by a local MXC microVM. The sample prints the Python from the model's tool call, the model's reply and the recorded tool result. Success requires generated code, a final successful tool result with **73** on stdout, and a matching agent reply.

## Prerequisites

- An x86-64 Linux host with read/write access to `/dev/kvm`, or x64 Windows with Windows Hypervisor Platform enabled.
- Python 3.13, `uv`, and the repository checkout containing this experimental sample. It uses the workspace version of `maf-sandbox-mxc` with `prepare` and `LocalMxcWorkspaces`. Allow several GiB of private local disk space for the runtime and model.
- A running tool-capable chat model. For the default local setup, start Ollama and run `ollama pull qwen3:4b-instruct-2507-q4_K_M`. The host connects at `http://127.0.0.1:11434/v1`. [Ollama model](https://ollama.com/library/qwen3:4b-instruct-2507-q4_K_M)
- The pinned MXC native ZIP for your platform. The following commands download it from the [candidate build](https://github.com/sokolaidev/maf-extensions/actions/runs/48676789379) using a GitHub CLI account with artifact read access.

## Run from the repository root

**Linux**

```bash
gh run download 48676789379 --repo sokolaidev/maf-extensions --name mxc-linux-x86_64 --dir "$HOME/mxc-bundles"
uv run --locked --python 3.13 python samples/experimental/local_mxc_codeact/agent.py --root "$HOME/.mxc-codeact" --bundle "$HOME/mxc-bundles/mxc-linux-x86_64.zip"
```

**Windows PowerShell**

```powershell
gh run download 48676789379 --repo sokolaidev/maf-extensions --name mxc-windows-x86_64 --dir "$HOME/mxc-bundles"
uv run --locked --python 3.13 python samples/experimental/local_mxc_codeact/agent.py --root "$HOME/.mxc-codeact" --bundle "$HOME/mxc-bundles/mxc-windows-x86_64.zip"
```

Leave the native ZIP intact. MXC verifies its digest and creates a pristine startup snapshot and a SQLite journal on first use. Later runs with the same root can omit `--bundle`. The LLM is required on every run. See the [MXC package guide](../../../packages/maf-sandbox-mxc/README.md#native-bundle-qualification-and-distribution) for bundle distribution and retention.

## Model configuration

| Setting | Purpose |
| --- | --- |
| `OPENAI_BASE_URL` | Host-side OpenAI-compatible endpoint. Defaults to local Ollama. The endpoint receives the task and tool results. |
| `OPENAI_CHAT_MODEL` | Tool-capable model served by that endpoint. Defaults to `qwen3:4b-instruct-2507-q4_K_M`. |
| `--model NAME` | Override the model name for one run. |

## Storage and cleanup

The host injects `root/state` for durable MXC data and `LocalMxcWorkspaces(root/workspaces)` for temporary setup work. Guest networking stays closed and guest host tools are disabled. Each invocation gets its own conversation, disposes that scope and closes the backend. The verified runtime and SQLite journal remain available for reuse. The console displays model-generated code and tool output, and journal results can retain program output. To discard sample data, stop the sample and remove the private root you supplied.
