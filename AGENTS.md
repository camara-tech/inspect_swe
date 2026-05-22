# AGENTS.md — inspect_swe

## Project Overview

`inspect_swe` is a Python library providing software engineering agents for [Inspect AI](https://inspect.aisi.org.uk/). Agents run inside sandboxes (Docker or Kubernetes) and route all model calls through Inspect's bridging layer.

**Package name:** `inspect_swe` | **Min Python:** 3.10 | **Build:** hatchling + hatch-vcs

---

## Dev Environment

Managed via Nix flake + direnv (Python 3.11, uv, ruff, mypy).

```bash
direnv allow          # activate nix shell + auto-runs: uv sync --all-extras
```

| Command | Purpose |
|---|---|
| `make sync` | `uv sync --all-groups --all-extras` |
| `make check` | `ruff format`, `ruff check --fix`, `mypy src tests` |
| `make test` | `pytest` |

---

## Source Layout

```
src/inspect_swe/
  __init__.py          # Public API (all exports)
  _registry.py         # Inspect AI plugin entry point
  _claude_code/        # Claude Code agent + event parsing
  _codex_cli/          # Codex CLI agent
  _gemini_cli/         # Gemini CLI agent
  _mini_swe_agent/     # mini-swe-agent (pip wheel-based, v2 only)
  _opencode/           # OpenCode agent
  acp/                 # Agent Client Protocol (ACP) support
    agent.py           # ACPAgent abstract base class
    client.py          # acp_connection context manager
    _agents/           # Interactive ACP variants (claude_code, codex_cli, gemini_cli)
  _tools/              # download_agent_binary public tool
  _util/
    agentbinary.py     # Binary download/cache/install to sandbox
    agentwheel.py      # Wheel download via pip + install via uv (mini-swe-agent)
    centaur.py         # CentaurOptions + run_centaur (human-in-the-loop)
    sandbox.py         # SandboxPlatform detection, bash_command, SANDBOX_INSTALL_DIR
    ...
```

---

## Public API

```python
from inspect_swe import (
    claude_code, codex_cli, gemini_cli, mini_swe_agent, opencode,  # agents
    ACPAgent, ACPAgentParams, acp_connection, bridge_mcp_to_acp,   # ACP
    interactive_claude_code, interactive_codex_cli, interactive_gemini_cli,
    CentaurOptions, SandboxPlatform,
    download_agent_binary, cached_agent_binaries, AgentBinary,
    download_wheels_tarball,
)
```

---

## Agents

All five agents share the same core signature pattern:

| Agent | Binary/Wheel | Port base | Version param |
|---|---|---|---|
| `claude_code` | Binary (npm) | 3000 | `"auto"/"sandbox"/"stable"/"latest"/"x.x.x"` |
| `codex_cli` | Binary | 3000 | same |
| `gemini_cli` | Binary | 3000 | same |
| `opencode` | Binary (node) | 3000 | same |
| `mini_swe_agent` | Wheel (PyPI) | 4000 | `"stable"/"sandbox"/"latest"/"x.x.x"` (v2+ only) |

**Common parameters** (all agents):
- `system_prompt`, `attempts`, `centaur`, `model`, `model_aliases`, `filter`
- `cwd`, `env`, `user`, `sandbox`, `version`
- `mcp_servers`, `bridged_tools` (not `mini_swe_agent`)
- `skills` (claude_code, codex_cli, gemini_cli, opencode)

### Binary install mechanism (`_util/agentbinary.py`)
- `ensure_agent_binary_installed()` — checks sandbox PATH first, then downloads, caches, and writes to `/var/tmp/.5c95f967ca830048/<binary>-<ver>-<platform>`
- Version resolution is process-level cached to avoid concurrent API rate-limits
- Concurrent installs are serialized via `concurrency(f"{binary}-install", 1)`

### Wheel install mechanism (`_util/agentwheel.py`)
- `ensure_agent_wheel_installed()` — downloads wheel tarball via `pip download` on host, writes tarball to sandbox, extracts + installs with embedded `uv` binary
- `uv` binary (`/var/tmp/.uv`) downloaded from GitHub releases, pinned to `UV_VERSION = "0.9.27"`
- Wheel tarballs cached locally (LRU, 5 entries)

---

## Key Concepts

### Sandbox model bridge
All agents use `sandbox_agent_bridge(state, model=..., port=..., ...)` to intercept model API calls from within the sandbox. The bridge listens on `localhost:<port>` inside the sandbox and proxies to Inspect's model layer.

### Centaur mode
`centaur=True` (or `CentaurOptions(...)`) wires the agent's CLI + env vars into a `human_cli()` interactive session, enabling human-in-the-loop use.

### Bridged tools
`BridgedToolsSpec` wraps host-side Inspect `Tool` objects as MCP servers accessible to the agent in the sandbox. Pass via `bridged_tools=[BridgedToolsSpec(name="...", tools=[...])]`.

### Skills
Pass `skills=[Path("path/to/skill-dir")]` to install skill instructions into the agent's skills directory (e.g., `.claude/skills/` for claude_code, `~/.config/opencode/skills/` for opencode).

### ACP (Agent Client Protocol)
`ACPAgent` is an abstract base class for agents that speak the ACP protocol. Subclasses implement `_start_agent()` as an async context manager yielding `(proc, bridge)`. The base class manages connection lifecycle, session creation, and MCP server announcement.

### SandboxPlatform
Detected at runtime: `linux-x64`, `linux-arm64`, `linux-x64-musl`, `linux-arm64-musl`.

---

## Testing

```bash
pytest                      # unit/fast tests only
pytest --runslow            # include slow tests
pytest --runapi             # include API-dependent tests
pytest --runflaky           # include flaky tests
```

**Markers:** `@pytest.mark.slow`, `@pytest.mark.api`, `@pytest.mark.flaky`

**Skip helpers** (in `tests/conftest.py`):
- `@skip_if_no_docker`, `@skip_if_no_k8s`
- `@skip_if_no_anthropic`, `@skip_if_no_openai`, `@skip_if_no_google`
- `@skip_if_github_action`

Most tests require a running Docker daemon or Kubernetes cluster and API keys. Run `pytest --co` to preview collected tests.

**Fixtures:** `wheels_cache_cleanup` (isolates wheel cache to temp dir), `mock_pip_download_failure`.

**Test format:** Given-When-Then; each given/when/then encapsulated in its own function.

---

## Linting / Typing

- **Ruff:** `select = [E, W, F, D, I, B, SIM101]`, `ignore = [E203, E501, D10, D212, D415]`, pydocstyle convention: Google
- **Mypy:** `strict = True`, `mypy_path = src`, `python_executable = .venv/bin/python`
- Supported Python: 3.10, 3.11

---

## CI (`.github/workflows/build.yaml`)

Matrix: Python 3.10 and 3.11.  
Jobs: `py-ruff` → `py-mypy` → `py-test` → `py-build`  
Triggers: push/PR to `main` or `release/**`.
