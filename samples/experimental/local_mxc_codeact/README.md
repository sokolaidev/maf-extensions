# Local MXC with CodeAct

Run a pandas calculation inside a local MXC microVM. The host gives CodeAct an MXC-backed `SandboxRouter` and checks that the `execute_code` tool printed **73** for three sales rows. The default run submits a fixed program. Add `--model` to have a local agent write and execute the Python.

## First run

Use an x86-64 Linux host with read/write access to `/dev/kvm`, or x64 Windows with Windows Hypervisor Platform enabled. Use a private local filesystem with several GiB free for runtime setup and execution. This experimental sample uses the workspace version of `maf-sandbox-mxc` that supplies `prepare` and `LocalMxcWorkspaces`. Run from the repository root on the branch containing the sample.

Download the platform ZIP from the [pinned candidate build](https://github.com/sokolaidev/maf-extensions/actions/runs/48676789379). GitHub CLI requires a signed-in account with artifact read access. On Linux:

```bash
gh run download 48676789379 --repo sokolaidev/maf-extensions --name mxc-linux-x86_64 --dir "$HOME/mxc-bundles"
uv run --locked --python 3.13 python samples/experimental/local_mxc_codeact/agent.py --root "$HOME/.mxc-codeact" --bundle "$HOME/mxc-bundles/mxc-linux-x86_64.zip"
```

On Windows PowerShell:

```powershell
gh run download 48676789379 --repo sokolaidev/maf-extensions --name mxc-windows-x86_64 --dir "$HOME/mxc-bundles"
uv run --locked --python 3.13 python samples/experimental/local_mxc_codeact/agent.py --root "$HOME/.mxc-codeact" --bundle "$HOME/mxc-bundles/mxc-windows-x86_64.zip"
```

Leave the native ZIP intact. MXC verifies its digest and creates a pristine startup snapshot and a SQLite journal on first use. Later runs with the same root can omit `--bundle`. Public release availability and artifact retention are described in the [MXC package guide](../../../packages/maf-sandbox-mxc/README.md#native-bundle-qualification-and-distribution).

## Let a local model write the program

Start an OpenAI-compatible Ollama endpoint at `http://127.0.0.1:11434/v1` with a tool-capable model installed. Pass its installed name, for example:

```sh
uv run --locked --python 3.13 python samples/experimental/local_mxc_codeact/agent.py --root "$HOME/.mxc-codeact" --model qwen3:8b
```

The host sends the task and tool results to the loopback endpoint. Guest egress stays closed and guest host tools are disabled. The sample exits with an error if the agent skips the tool or the recorded result lacks the successful verdict and expected stdout.

## Storage and cleanup

The sample is the host. It injects `root/state` for durable MXC data and `LocalMxcWorkspaces(root/workspaces)` for temporary setup work. Each invocation gets its own conversation, disposes that scope and closes the backend. The verified runtime and SQLite journal remain available for reuse. Journal results can contain program output. To discard all sample data, stop any sample process and remove the private root you supplied.
