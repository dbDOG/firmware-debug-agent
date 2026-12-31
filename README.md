# firmware-debug-agent

**English** | [简体中文](README.zh-CN.md)

[![Release](https://img.shields.io/badge/release-v1.0.0-2563eb.svg)](https://github.com/dbDOG/firmware-debug-agent/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-16a34a.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B%20%28stdlib%29-3776ab.svg)](https://www.python.org/downloads/)
[![Companion MCP](https://img.shields.io/badge/jlink--mcp-v0.8.0--fwdbg.2-4f46e5.svg)](https://github.com/dbDOG/jlink-mcp)

Bring AI coding assistants into embedded firmware development and debugging.

Firmware Debug Agent is an AI-assisted debugging toolkit for ARM Cortex-M microcontrollers. Using natural language, you can work with your AI assistant to analyze projects, verify firmware images, flash targets, inspect serial logs, and perform source-level GDB breakpoint debugging and fault diagnosis.

With project isolation, firmware consistency verification, and explicit hardware-action approval gates, it helps reduce the risk of accidental operations during live hardware debugging.

## What You Can Do

Once configured, you can ask your AI coding host in plain language:

- **Non-reset fault diagnosis**: *"Check the workspace and station config, attach to the Cortex-M target in preserve-state mode without resetting it, and diagnose why the board hit HardFault."*
- **Safe Build → Flash → Verify**: *"Verify that the newly built ELF/HEX image matches our target Flash range and does not touch the Bootloader, ask for confirmation before flashing, and confirm the firmware boots cleanly."*
- **Source-level GDB inspection**: *"Run a short-halt inspection on `g_motor_state`, inspect the peripheral registers via SVD, and detach cleanly leaving the MCU running."*
- **Combined UART + SWD fault analysis (Full profile)**: *"Capture recent UART logs from Serial-Agent, correlate the last error frame with the source code, and inspect the fault registers over J-Link if needed."*

## System Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-en-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-en-light.svg">
  <img alt="firmware-debug-agent system architecture showing the AI coding host loading two peer Skills and Python scripts while calling dbDOG/jlink-mcp and optional Serial-Agent MCP directly" src="docs/assets/architecture-en-light.svg" width="100%">
</picture>

- **No MCP relay gateway**: Your AI host loads the two peer Skills ([`firmware-debug-workflow`](skills/firmware-debug-workflow/) and [`firmware-debug-gdb`](skills/firmware-debug-gdb/)) and runs 12 stdlib-only Python 3 scripts, while calling `dbDOG/jlink-mcp` (and optional `Serial-Agent MCP`) directly over `stdio`.
- **Decoupled modules**: Compilation, flashing, SWD/GDB debugging, and UART serial communication are independent. Keil MDK is optional; external prebuilt `ELF`/`AXF`/`HEX`/`BIN` artifacts are supported.
- **Three-layer isolation**: Project configs live in Git; station configs and OS-locked session records stay outside your firmware repository under `FIRMWARE_DEBUG_HOME`.

---

## Quick Installation

### 1. Choose Your Profile: Standard vs. Full

| Dimension | Standard Profile (Recommended Default) | Full Profile (+ UART / USB CDC) |
| --- | --- | --- |
| **Capabilities** | Project analysis, build/prebuilt image gates, J-Link Flash, SWD/GDB source debugging, RTT, SVD register decoding, crash triage | Everything in Standard + **UART/USB CDC serial logging, interactive commands, and optional IDE bridge** |
| **VS Code Dependency** | **Not required** (integrates via standard MCP `stdio` and Skills) | **Required** (VS Code `>=1.85.0` + `ranceowo.serialagent-vscode@1.2.1` + Bridge) |
| **Keil MDK Dependency** | **Optional** (supports external prebuilt `ELF`/`HEX`/`BIN`) | **Optional** (same as Standard) |
| **Required MCP Servers** | `dbDOG/jlink-mcp` (`0.8.0-fwdbg.2`, 49 tools) | `dbDOG/jlink-mcp` + `Rance-OwO/Serial-Agent` (`69d1933`, 14 tools) |

> **What works with only this main repository?** With **Python 3.10+** alone (no MCP, no VS Code, no Keil, no hardware), you can run offline project discovery, config schema validation, Flash/Bootloader boundary checks, dependency auditing, Skill packaging, and code/log review.

### 2. Component Sources, Compatible Versions & Downloads

| Category | Component | Compatible / Verified Version | Official Source |
| --- | --- | --- | --- |
| **Included in main repo** | 2 Agent Skills, 12 Python 3 scripts, templates & synthetic demo | `v1.0.0` | [dbDOG/firmware-debug-agent](https://github.com/dbDOG/firmware-debug-agent) |
| **Companion Fork (Standard)** | `dbDOG/jlink-mcp` (49 tools; **build from source**) | `v0.8.0-fwdbg.2` | [dbDOG/jlink-mcp](https://github.com/dbDOG/jlink-mcp) |
| **Host tools (Standard)** | Python 3 / Node.js & npm / SEGGER J-Link / Arm GNU GDB | Python `>=3.10`, Node `>=18`, J-Link `V7.x/V8.x`, GDB `>=12.0` | [Python](https://www.python.org/downloads/) · [Node.js](https://nodejs.org/en/download) · [SEGGER J-Link](https://www.segger.com/downloads/jlink/) · [Arm GNU Toolchain](https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads) |
| **Serial extensions (Full only)** | VS Code + `Rance-OwO/Serial-Agent` MCP + VS Code extension | VS Code `>=1.85.0`, commit `69d1933`, extension `1.2.1` | [VS Code](https://code.visualstudio.com/download) · [Serial-Agent `69d1933`](https://github.com/Rance-OwO/Serial-Agent/archive/69d19338ef1eface1efba3b879b65010380492fd.zip) · [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=ranceowo.serialagent-vscode) |
| **Optional toolchain** | Keil MDK v5 (`µVision / UV4.exe`) | Keil MDK v5 (legacy Keil 4 not required) | [Keil MDK](https://www.keil.com/download/product/) |

<details>
<summary><strong>Upstream components you should NOT install (avoid Skill &amp; tool conflicts)</strong></summary>

- **Do not run `npx -y jlink-mcp`**: that fetches upstream `Klievan/jlink-mcp` (`v0.8.0`, 48 tools), which lacks `gdb_short_halt_experiment`, `exitPolicy`, Windows MI async interrupt, and safe `DEMCR` RMW cleanup.
- **Do not enable `jlink-mcp/skills/embedded-debugging`** alongside `firmware-debug-agent`; register only the MCP server (`out/mcp/standalone.js`).
- **Do not reinstall `notnameuse/embedded-debug-skill`** (already absorbed and adapted into this repo) or overlapping Skills from `zhinkgit/embeddedskills` (`workflow`, `jlink`, `keil`, `serial`).
- **Full profile note**: do not launch `dist/index.js` (61-byte stub) or npm `@ranceowo/serial-agent-mcp@1.1.0` (13 tools, missing `run_custom_command`). See [docs/dependencies.md](docs/dependencies.md) for full details.

</details>

### 3. Step-by-Step Setup & Verification (Expand Your Profile)

Use a sibling workspace layout so every command's working directory is explicit and consistent:

```text
workspace/
├── firmware-debug-agent/   # v1.0.0
├── jlink-mcp/              # v0.8.0-fwdbg.2
└── Serial-Agent/           # Full profile only (commit 69d1933)
```

<details open>
<summary><strong>Standard Profile — Complete Setup (Recommended Default, No VS Code or Keil)</strong></summary>

**Step 1 — Create `workspace/` and clone both release tags** (network required; run from your chosen **parent directory**, e.g. `<YOUR_DEV_DIR>` or `~/dev`):

```powershell
mkdir workspace
cd workspace
git clone --branch v1.0.0 https://github.com/dbDOG/firmware-debug-agent.git
git clone --branch v0.8.0-fwdbg.2 https://github.com/dbDOG/jlink-mcp.git
```

**Step 2 — Enter the main repo, run pre-install check & initialize runtime storage** (starting from `workspace/`):

```powershell
cd firmware-debug-agent

# Check host prerequisites (Python, Node.js, SEGGER J-Link, Arm GNU GDB)
# Note: jlink-mcp reports MISSING until Step 3 builds it — this is expected before build.
python -B scripts/check_dependencies.py --profile standard

# Initialize private runtime storage outside your firmware Git repo
# Windows PowerShell:
python -B scripts/init_environment.py --data-home "$env:USERPROFILE\.firmware-debug" --json
# macOS / Linux (Bash):
# python3 -B scripts/init_environment.py --data-home "$HOME/.firmware-debug" --json
```

**Step 3 — Build the companion `jlink-mcp` fork from source** (network required for `npm ci`; starting from `workspace/firmware-debug-agent/`):

```powershell
cd ../jlink-mcp
npm ci
npm run build
```

**Step 4 — Package & install both Skills into your AI host** (offline; starting from `workspace/jlink-mcp/`):

```powershell
cd ../firmware-debug-agent
python -B scripts/package_skills.py build-package --out dist/skills --json
python -B scripts/package_skills.py install --source dist/skills --dest "<YOUR_AGENT_SKILLS_DIR>" --json
python -B scripts/package_skills.py verify --dest "<YOUR_AGENT_SKILLS_DIR>" --json
```

**Step 5 — Register `jlink-mcp` in your AI host's MCP config**:

```json
{
  "mcpServers": {
    "jlink-mcp": {
      "command": "node",
      "args": ["<PATH_TO_WORKSPACE>/jlink-mcp/out/mcp/standalone.js"],
      "env": {
        "JLINK_INSTALL_DIR": "<SEGGER_JLINK_DIR>",
        "GDB_PATH": "<ARM_GNU_TOOLCHAIN_DIR>/bin/arm-none-eabi-gdb.exe",
        "JLINK_INTERFACE": "SWD",
        "JLINK_SPEED": "1000"
      }
    }
  }
}
```

**Placeholders you must replace with your local paths**:

| Placeholder | Meaning & Example |
| --- | --- |
| `<YOUR_AGENT_SKILLS_DIR>` | Directory where your AI host loads Skills (e.g., workspace `.agents/skills` or host Skills folder) |
| `<PATH_TO_WORKSPACE>` | Absolute path to the `workspace` folder above (use `/` or escaped `\\` in JSON) |
| `<SEGGER_JLINK_DIR>` | SEGGER J-Link installation directory containing `JLinkGDBServerCL` |
| `<ARM_GNU_TOOLCHAIN_DIR>` | Arm GNU Toolchain root folder (drop `.exe` on Linux/macOS) |
| `<MCP_CONFIG_JSON>` | Absolute path to your AI host's MCP config JSON file |

**Step 6 — Verify Standard installation** (run from `workspace/firmware-debug-agent/`):

```powershell
# 1. Static dependency re-check (expects PASS / exit code 0 for Standard profile)
#    If SEGGER J-Link or Arm GNU GDB is not on PATH, also pass --station "<STATION_JSON>" or --jlink-dir / --gdb-path
python -B scripts/check_dependencies.py --profile standard --jlink-mcp-path "../jlink-mcp"

# 2. Live MCP contract probe (verifies version 0.8.0-fwdbg.2 and all 49 tools)
python -B scripts/check_dependencies.py --profile standard --runtime-probe --mcp-config "<MCP_CONFIG_JSON>" --trust-mcp-entry jlink-mcp
```

Restart or refresh your AI host and run a zero-hardware Skill discovery check:

> *"List the firmware-debug Skills you have loaded and summarize when each applies. Do not call any MCP tools or touch hardware."*

</details>

<details>
<summary><strong>Full Profile — Incremental Setup (Adds UART/USB CDC &amp; VS Code Bridge on Top of Standard)</strong></summary>

After completing **Standard Steps 1–6** above, add these 4 components for UART/USB CDC serial logging, interactive commands, and IDE bridging: **Visual Studio Code (`>=1.85.0`)**, upstream **`Rance-OwO/Serial-Agent` commit `69d19338ef1eface1efba3b879b65010380492fd`** (14-tool MCP server), **`ranceowo.serialagent-vscode@1.2.1`**, and the extension-managed local **Bridge (`~/.serialagent/bridge.json`)**.

**Incremental Step 1 — Fetch the pinned `Serial-Agent` commit** (network required; starting from `workspace/firmware-debug-agent/`):

```powershell
cd ..
git clone https://github.com/Rance-OwO/Serial-Agent.git
cd Serial-Agent
git checkout 69d19338ef1eface1efba3b879b65010380492fd
```

> Alternatively, download the [official `69d1933` source archive](https://github.com/Rance-OwO/Serial-Agent/archive/69d19338ef1eface1efba3b879b65010380492fd.zip) and extract it to `workspace/Serial-Agent/`.

**Incremental Step 2 — Build the 14-tool MCP entrypoint** (network required; run from `workspace/Serial-Agent/`):

```powershell
npm ci
npm run build --workspace=packages/serialagent-mcp
```

Confirm the versioned entrypoint exists at:
`workspace/Serial-Agent/packages/serialagent-mcp/dist/serial-agent-mcp-1.1.0.js`
(**Never** use the 61-byte `dist/index.js` stub or the 13-tool npm package `@ranceowo/serial-agent-mcp@1.1.0`.)

**Incremental Step 3 — Install & activate the VS Code extension and Bridge**:

1. Install **Visual Studio Code (`>=1.85.0`)**, then install the verified extension version:
   ```powershell
   code --install-extension ranceowo.serialagent-vscode@1.2.1
   ```
   (Or install `1.2.1` from the [VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=ranceowo.serialagent-vscode).)
2. Open VS Code and activate the **Serial Agent** extension view so it starts the local Bridge and writes `~/.serialagent/bridge.json`.
3. **Never print raw `bridge.json` contents** (it contains a local auth token); Step 5 below checks Bridge health automatically with token redaction.

**Incremental Step 4 — Register `serial-agent` in your AI host's MCP config**:

Keep your existing `jlink-mcp` entry and append `serial-agent` (replace `<PATH_TO_WORKSPACE>` with your local path):

```json
{
  "mcpServers": {
    "jlink-mcp": { "...": "keep Standard entry" },
    "serial-agent": {
      "command": "node",
      "args": ["<PATH_TO_WORKSPACE>/Serial-Agent/packages/serialagent-mcp/dist/serial-agent-mcp-1.1.0.js"]
    }
  }
}
```

**Incremental Step 5 — Final `--profile full` verification** (starting from `workspace/Serial-Agent/`):

```powershell
cd ../firmware-debug-agent

# 1. Static Full profile check (verifies extension 1.2.1 and redacted Bridge health)
python -B scripts/check_dependencies.py --profile full --jlink-mcp-path "../jlink-mcp" --serial-agent-mcp-path "../Serial-Agent/packages/serialagent-mcp/dist/serial-agent-mcp-1.1.0.js"

# 2. Live dual-MCP contract probe (verifies 49 jlink-mcp tools + 14 serial-agent tools)
python -B scripts/check_dependencies.py --profile full --runtime-probe --mcp-config "<MCP_CONFIG_JSON>" --trust-mcp-entry jlink-mcp --trust-mcp-entry serial-agent
```

> Note: If your MCP config key is `serialagent`, pass `--trust-mcp-entry serialagent`. At upstream commit `69d1933`, `package.json` declares `1.1.0` while MCP `initialize` returns `1.0.1`; this is a known upstream metadata quirk and the probe validates all 14 tool schemas directly.

</details>

For non-Keil prebuilt firmware setup, uninstallation, and full configuration details, see [docs/installation.md](docs/installation.md) and [docs/dependencies.md](docs/dependencies.md).

---

## First Debugging Session

1. **Try the synthetic demo offline (optional, no hardware needed)** (run from `workspace/firmware-debug-agent/`):

   ```powershell
   python -B scripts/validate_configs.py --project "examples/generic-cm4-demo/debug/targets/rev-a-app.json" --station "examples/generic-cm4-demo/station.demo.json" --json
   ```
2. **Create your project & station configs** following [docs/configuration.md](docs/configuration.md) (`debug/project.json` in your firmware repo + machine-private station JSON in `FIRMWARE_DEBUG_HOME/stations/`).
3. **Start with a non-reset preserve-state attach prompt** (hardware connected over J-Link SWD, with **hazardous physical loads isolated**):
   > *"Run pre-flight checks for my current project and station. Attach in preserve-state mode without resetting the MCU, read the core and fault registers, and detach cleanly leaving the target running."*

> **Important (Non-Reset Attach Is NOT Non-Intrusive)**: Even without resetting the MCU, SWD/GDB attach (`Preserve Attach`) **still pauses CPU execution, modifies debug control registers, and interrupts real-time peripherals and control loops** (such as USB, PWM, and watchdogs). Verify safe hardware test conditions before attaching.

For end-to-end workflows (Keil builds, external prebuilt ELF/HEX/BIN without Keil, and GDB sessions), see [docs/usage.md](docs/usage.md) and [docs/examples.md](docs/examples.md).

---

## Safety Boundaries & Compatibility Scope

- **Skills are guidance, not a hardware lock**: `SKILL.md` rules and Python pre-flight scripts reduce debugging hazards, but cannot physically stop an AI host running in unrestricted auto-approve mode from calling raw MCP tools (`flash`, `erase`, `write_memory`, `reset`, `halt`). Always keep host tool-approval prompts enabled for destructive operations.
- **Physical load isolation**: Halting or resetting an MCU freezes PWM outputs, watchdogs, and control loops. Disconnect hazardous loads (motors, heaters, high-voltage stages) before attaching a debugger.
- **Honest recovery limits**: Ordered teardown and safe `DEMCR` read-modify-write cleanup reduce the risk of leaving targets in a bad state, but no tool can guarantee safe recovery for every MCU or hardware condition.
- **Host & hardware verification scope**: The toolkit uses standard MCP (`stdio`) and Markdown Skills, but **MCP protocol compatibility does not mean every AI host has been verified**. Real AI routing and Skill discovery have been verified on **Antigravity CLI** (against isolated Recording Mock MCPs), and live hardware verification was performed on a single **Windows + ARM Cortex-M4 + SEGGER J-Link SWD** reference bench. Other AI hosts (such as Claude Code, Codex, and Cursor), other MCUs/probes, and Linux/macOS live hardware runs are not yet end-to-end verified—see [docs/verification-matrix.md](docs/verification-matrix.md) and [docs/safety.md](docs/safety.md).

---

## Documentation

| Document | Contents |
| --- | --- |
| [docs/quick-start.md](docs/quick-start.md) | Step-by-step walkthrough from clone to first prompt |
| [docs/installation.md](docs/installation.md) | Full host setup, MCP registration templates, and uninstallation |
| [docs/dependencies.md](docs/dependencies.md) | Standard vs. Full baseline, official download URLs, exit codes, conflict handling |
| [docs/configuration.md](docs/configuration.md) | Project, station, and session schema reference |
| [docs/usage.md](docs/usage.md) | Workflow patterns, Keil builds, and external prebuilt ELF/HEX/BIN without Keil |
| [docs/architecture.md](docs/architecture.md) | System topology, `L0`–`L3` tiering, safe state machine, enforcement layers |
| [docs/safety.md](docs/safety.md) | Hardware safety model, approval gates, and recovery boundaries |
| [docs/mcp-compatibility.md](docs/mcp-compatibility.md) | Upstream vs. fork MCP tool contract (`v0.8.0` vs. `0.8.0-fwdbg.2`) |
| [docs/verification-matrix.md](docs/verification-matrix.md) | Offline vs. single-bench hardware verification evidence |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common setup, probe, GDB, and Serial-Agent issues |
| [docs/examples.md](docs/examples.md) | Annotated natural-language debugging scenarios |
| [docs/case-study-dwt-demcr-conflict.md](docs/case-study-dwt-demcr-conflict.md) | Engineering note on safe Cortex-M `DEMCR` RMW disarm |

---

## Upstream Projects & Acknowledgements

This project builds on and integrates with open-source work from the embedded and MCP communities, including [Klievan/jlink-mcp](https://github.com/Klievan/jlink-mcp), [Rance-OwO/Serial-Agent](https://github.com/Rance-OwO/Serial-Agent), [notnameuse/embedded-debug-skill](https://github.com/notnameuse/embedded-debug-skill), and [zhinkgit/embeddedskills](https://github.com/zhinkgit/embeddedskills).

See [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md), [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), and [docs/project-origins.md](docs/project-origins.md) for full attribution and license notices.

---

## Feedback, Contributing & License

- **Bug reports & feature requests**: Open an issue on [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues).
- **Security & hardware safety defects**: Please read [SECURITY.md](SECURITY.md) before reporting.
- **Contributing**: See [CONTRIBUTING.md](CONTRIBUTING.md) for architecture boundaries and contributor offline checks.
- **License**: Released under the [MIT License](LICENSE) (`Copyright (c) 2026 dbDOG`).
