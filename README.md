# Firmware Debug Agent

**English** | [简体中文](README.zh-CN.md)

A configuration-driven, hardware-safety-first embedded debugging workflow and offline verification toolkit for AI coding agents.

`firmware-debug-agent` pairs two peer Agent Skills ([`firmware-debug-workflow`](skills/firmware-debug-workflow/) and [`firmware-debug-gdb`](skills/firmware-debug-gdb/)) with zero-dependency Python 3 preflight scripts and two independent MCP servers (`Serial Agent MCP` and `J-Link MCP`). It helps AI assistants understand your actual MCU project, inspect serial logs, verify firmware images before flashing, perform source-level GDB debugging, preserve volatile fault context, and follow ordered teardown steps to reduce the risk of leaving a target stuck or misconfigured—while recognizing that software workflows cannot guarantee safe recovery for every target device under all hardware or firmware conditions.

> **Release Status (`1.0.0`)** — Official source-only dual-repository release prepared for GitHub (`https://github.com/dbDOG/firmware-debug-agent` and `https://github.com/dbDOG/jlink-mcp`).
> - **Distribution & Reporting**: Source-only on GitHub (no npm package, MCP Registry entry, or prebuilt binaries). Normal feedback uses [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues); security vulnerabilities use GitHub **Private Vulnerability Reporting** (requires enabling once hosted). No personal email is published.
> - **Companion Fork**: Use the source-built companion fork `jlink-mcp` (`0.8.0-fwdbg.2`, 49 tools) in a sibling directory alongside this repository. Do **not** use `npx -y jlink-mcp` as a substitute for the companion fork (that installs upstream `v0.8.0`, 48 tools).

---

## Why This Project Exists

Calling raw debug-probe or serial MCP tools directly from an AI assistant tends to fail in predictable ways on real hardware:

- **Wrong target or image**: Flashing a Bootloader build into an App slot, or loading stale `.axf`/`.elf` symbols that do not match the running board.
- **Destroyed fault context**: Running `reset` or halting indiscriminately before capturing RAM/register evidence from a live crash.
- **Unsafe debugger teardown**: Leaving hardware breakpoints armed, clearing Cortex-M `DEMCR = 0` (which stalls firmware using `DWT->CYCCNT`), or killing GDB on Windows via `SIGINT`.
- **Silent failure loops**: Treating timeouts or dropped TCP sessions as "CPU halted" or continuing writes after an ambiguous `TIMEOUT`.

`firmware-debug-agent` sits between the AI host and the hardware MCP servers as an explicit workflow, configuration, and offline safety-gate layer—without adding a relay/gateway MCP.

## Architecture

```mermaid
flowchart TB
    Dev["Embedded Developer<br/>(Natural Language)"] --> Host["AI Coding Host<br/>(Claude Code / Codex / Cursor / Antigravity)"]

    subgraph Repo1["firmware-debug-agent (This Repository)"]
        direction TB
        W["Skill: firmware-debug-workflow<br/>Triage, evidence routing & Build-Flash-Verify"]
        G["Skill: firmware-debug-gdb<br/>Source-level GDB (Probe Test / Preserve Attach / Launch)"]
        Py["12 Python 3 Offline Scripts (Stdlib Only)<br/>Discovery, Keil build, ELF/HEX/BIN gates, dep check, session locks"]
        Cfg["3-Layer Config & State<br/>Project / Station (private) / Session (locked)"]
    end

    Host --> W
    Host --> G
    W --> Py
    G --> Py
    Py --> Cfg

    subgraph MCP["Two Independent MCP Servers (No Relay Gateway)"]
        SA["Serial Agent MCP<br/>(Upstream: Rance-OwO/Serial-Agent)<br/>UART logs, commands & optional Keil bridge"]
        JL["J-Link MCP Fork 0.8.0-fwdbg.2<br/>(Companion repo, 49 tools)<br/>SWD, GDB MI, SVD, RTT, Short-Halt & DEMCR RMW"]
    end

    Host -->|stdio / MCP| SA
    Host -->|stdio / MCP| JL

    subgraph Local["Local Toolchains (User-Installed, Not Bundled)"]
        UV4["Keil MDK (µVision / UV4.exe)<br/>Optional + IDE Bridge"]
        GDB["Arm GNU GDB (arm-none-eabi-gdb)"]
        SEGGER["SEGGER J-Link + JLinkGDBServerCL"]
    end

    HW["Target MCU Board<br/>(SWD + UART / USB CDC)"]

    SA --> UV4
    JL --> GDB
    JL --> SEGGER
    Py -.->|Offline DWARF check| GDB
    Py -.->|Controlled CLI build| UV4
    SEGGER -->|SWD| HW
    UV4 -.->|UART / USB CDC| HW
    SA -->|UART / USB CDC| HW
```

See [docs/architecture.md](docs/architecture.md) for component responsibilities, data flows, state machine, and enforcement boundaries between Skills, Python scripts, and MCP servers.

## What This Adds Over Raw MCP Calls

| Capability | Raw MCP Alone | With `firmware-debug-agent` + Companion Fork |
| --- | --- | --- |
| Project & variant isolation | Manual target/path reminders | Explicit `debug/targets/<profile>.json` binding; rejects ambiguous profiles |
| Flash safety before write | Depends on prompt obedience | Offline ELF32/Intel HEX/BIN load-address, SHA-256, and Bootloader range gates |
| Symbol trust | Assumes loaded ELF matches board | 3-tier trust (`UNTRUSTED` / `PARTIALLY_VERIFIED` / `TRUSTED`) before source debugging |
| Cortex-M teardown | Risk of `DEMCR = 0` or `$vKill` | Safe `DEMCR` RMW (preserves `TRCENA` / `DWT->CYCCNT`) and explicit `exitPolicy` |
| Windows GDB interrupt | `SIGINT` can terminate GDB process | Out-of-band MI `-exec-interrupt` on the same GDB PID and TCP connection |
| Timeout handling | Ambiguous retries | Treats `TIMEOUT` as `UNKNOWN`; freezes writes until passive evidence confirms state |
| Serial port discipline | Risk of orphaned locks | Explicit `user-owned` vs `agent-temporary` lifecycle and cleanup rules |

## Dual-Repository Workspace Layout

Clone both repositories as siblings under one workspace directory:

```text
workspace/
├── firmware-debug-agent/   # This repo (1.0.0): Skills, 12 Python scripts, configs, demo, tests, docs
└── jlink-mcp/              # Companion fork (0.8.0-fwdbg.2, 49 tools): source-only MIT fork of Klievan/jlink-mcp
```

Choose your installation profile (see [docs/dependencies.md](docs/dependencies.md)):
- **Standard** (no VS Code or Keil required): `firmware-debug-agent` + dual Skills + `jlink-mcp` fork (`0.8.0-fwdbg.2`, 49 tools) + Python 3.10+ + Node.js/npm + SEGGER J-Link + Arm GNU GDB. `Keil MDK (µVision / UV4.exe)` is optional (missing displays `OPTIONAL / NOT_INSTALLED` and still yields `PASS`).
- **Full** (no Keil required): Standard + VS Code (`>=1.85.0`) + unmodified upstream **`Rance-OwO/Serial-Agent`** (commit `69d1933`, 14 tools, entrypoint `dist/serial-agent-mcp-1.1.0.js`; note upstream `package.json` reads `1.1.0` while `initialize` returns `1.0.1`) + `ranceowo.serialagent-vscode@1.2.1` + Bridge.
- **Four decoupled modules**: Compilation, hardware flashing, online debugging, and serial communication are decoupled. If you already have valid ELF/AXF and BIN/HEX artifacts from another IDE/toolchain, register them via `session_record.py record-prebuilt` and debug or flash with `J-Link MCP` without installing Keil (`UV4.exe` is the Keil MDK 5 CLI binary, not legacy Keil 4; GCC/CMake/EIDE auto-build is not built-in).

## Quick Start (Offline Check After Cloning)

Requires **Python 3.10+** for `scripts/` (zero `pip` packages). Run these single-line commands from `workspace/firmware-debug-agent/` (compatible with **Windows PowerShell** and **Bash**). For the complete 8-step installation loop (including Skill host installation and MCP source build), see [docs/quick-start.md](docs/quick-start.md) and [docs/installation.md](docs/installation.md).

```powershell
# 1. Preview runtime storage initialization (zero writes)
python -B scripts/init_environment.py --data-home "<DATA_DIR>" --dry-run --json

# 2. Validate the synthetic Cortex-M4 example configs
python -B scripts/validate_configs.py --project "examples/generic-cm4-demo/debug/targets/rev-a-app.json" --station "examples/generic-cm4-demo/station.demo.json" --json

# 3. Package and verify standalone ordinary-file Skills (default version: 1.0.0)
python -B scripts/package_skills.py build-package --out dist/skills --json
python -B scripts/package_skills.py verify --dest dist/skills --json

# 4. Run offline dependency check (Standard profile, zero hardware, read-only)
python -B scripts/check_dependencies.py --profile standard --json

# 5. Run the offline unit test suite
python -B -m unittest discover -s tests -v
```

> **Important when registering `jlink-mcp`:** Register only the compiled MCP server (`out/mcp/standalone.js`). Do **not** simultaneously enable the fork's bundled `skills/embedded-debugging` Skill when using `firmware-debug-agent`, to avoid Skill routing conflicts.

## Natural-Language Usage Examples

- **Triage serial logs without touching SWD**: *"Check the recent UART log for watchdog resets or CRC errors. Do not attach J-Link or reset the board."*
- **Preserve a live fault scene**: *"Attach without resetting, read CFSR/HFSR/BFAR and the stacked PC/LR, and tell me the status before resuming."*
- **Source-level debugging**: *"Verify symbols first, set a hardware breakpoint at `app_tick`, inspect the local variables, step once, and detach with `leave-running`."*
- **Pre-flight a firmware image**: *"Run the offline Flash image safety check for `rev-a-app.json` and confirm it does not touch the Bootloader range."*

More end-to-end scenarios live in [docs/examples.md](docs/examples.md).

## Safety & Verification Scope

**Natural-language Skills are not hardware locks.** While `firmware-debug-agent` and its companion fork help reduce operational risk, no software workflow can guarantee safe recovery for every MCU, peripheral, or power stage in all conditions. Always pair this toolkit with host tool approvals and physical load isolation (motors, heaters, power stages) before halting, resetting, or flashing real hardware. See [docs/safety.md](docs/safety.md) and [SECURITY.md](SECURITY.md).

Current validation status summary (full breakdown in [docs/verification-matrix.md](docs/verification-matrix.md)):

- **Offline automated checks (`[Offline Verified]` / `[离线验证通过]`)**: `firmware-debug-agent` unit tests (`128/128`), `jlink-mcp` unit tests (`408/408`), Windows GNU GDB loopback RSP integration tests (`14/14`), MCP tool contracts (`49/49`), packaging, and cross-project isolation.
- **Natural-language routing (`[Mock MCP Only]`)**: `18/18` real AI model routing checks via Antigravity CLI against isolated Recording Mock MCP servers (not 18 physical hardware runs).
- **Physical board testing (`[Reference Bench Verified]` / `[单一参考平台已实测]`)**: Scoped to **one** Windows host + **one** ARM Cortex-M4 MCU + **one** J-Link SWD setup (historical internal test build `0.8.0-local.2-rc.1`: `gdb_short_halt_experiment`, `DEMCR.TRCENA` protection, `hbreak`/`next`/`step`/locals/backtrace, Windows MI async interrupt, USB CDC joint debug, and `leave-running`).
- **Not yet hardware-verified (`[Not Hardware Verified]` / `[未真机验证]`)**: Second MCU porting, Linux/macOS live hardware debugging, `exitPolicy: "reset"` on hardware, cross-process atomic probe locking, other AI model families/hosts, and direct bench re-test of freshly rebuilt `0.8.0-fwdbg.2` artifacts.

## Documentation Map

| Guide | Purpose |
| --- | --- |
| [docs/quick-start.md](docs/quick-start.md) | Complete 8-step onboarding (offline check + Skill install + MCP build) |
| [docs/architecture.md](docs/architecture.md) | Mermaid diagrams, Skill/MCP boundaries, 3-layer config |
| [docs/installation.md](docs/installation.md) | Dependencies, source-building `jlink-mcp`, MCP JSON templates, uninstalling |
| [docs/dependencies.md](docs/dependencies.md) | Standard vs Full profiles, pinned versions, download URLs, `check_dependencies.py` |
| [docs/configuration.md](docs/configuration.md) | `project.json`, `station.json`, `session-record.json` field reference |
| [docs/usage.md](docs/usage.md) | `L0`–`L3` task tiering, CLI helpers, closed-loop workflows |
| [docs/examples.md](docs/examples.md) | Natural-language prompts and expected Agent behavior |
| [docs/safety.md](docs/safety.md) | Defense-in-depth gates, physical isolation, `UNKNOWN` recovery |
| [docs/mcp-compatibility.md](docs/mcp-compatibility.md) | Upstream `v0.8.0` vs fork `0.8.0-fwdbg.2` vs `Serial Agent` |
| [docs/verification-matrix.md](docs/verification-matrix.md) | Offline tests, mock routing, bench scope, unverified gaps |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Common errors (`MISSING_GDB`, `PORT_OCCUPIED`, `DEMCR` stall, etc.) |
| [docs/project-origins.md](docs/project-origins.md) | Relationship to upstream projects and original additions |
| [docs/case-study-dwt-demcr-conflict.md](docs/case-study-dwt-demcr-conflict.md) | Deep dive: Cortex-M `DEMCR.TRCENA` / `DWT->CYCCNT` conflict |
| [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md) | Community acknowledgements |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | Full upstream MIT license texts and toolchain boundaries |

## License & Reporting

- Original work in this repository is licensed under the **MIT License** ([LICENSE](LICENSE), `Copyright (c) 2026 dbDOG`).
- Bug reports and feature requests: [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues) (no personal email is published).
- Security vulnerabilities: GitHub **Private Vulnerability Reporting** (see [SECURITY.md](SECURITY.md); requires enabling on the repository once created).
- Upstream projects retain their original copyright and MIT licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
