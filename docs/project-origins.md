# Project Origins & What We Added

`firmware-debug-agent` is an open-source integration, adaptation, and original-engineering project built on top of existing MIT-licensed embedded AI tooling. This document distinguishes **direct adaptation**, **fork derivation**, **external runtime dependencies**, **design inspiration**, and **original contributions**.

## 1. Attribution Matrix

| Upstream Project | License & Copyright | Relationship | Exact Role in This Project |
| --- | --- | --- | --- |
| [`notnameuse/embedded-debug-skill`](https://github.com/notnameuse/embedded-debug-skill) (`001a30c`) | MIT — Copyright (c) 2026 notnameuse | **Direct adaptation source** | Methodology and workflow structure adapted into `skills/firmware-debug-workflow/` (from `embedded-debugging`) and `skills/firmware-debug-gdb/` (from `keil-mcp-debug`). |
| [`Klievan/jlink-mcp`](https://github.com/Klievan/jlink-mcp) (`v0.8.0`, `ad0c023`) | MIT — Copyright (c) 2026 The Sprk Factory | **Fork derivation base + external runtime dependency** | Companion repository `jlink-mcp` (`0.8.0-fwdbg.2`) is a source-only fork of `v0.8.0`. This main repository contains only tool-contract fixtures (`tests/fixtures/`), not its source code. |
| [`Rance-OwO/Serial-Agent`](https://github.com/Rance-OwO/Serial-Agent) (`69d1933`) | MIT — Copyright (c) 2026 Rance | **Unmodified external runtime dependency** | Used directly at runtime for UART/USB CDC serial diagnostics and optional Keil IDE bridge actions. Referenced in `tests/fixtures/serial_agent_mcp_tools.json`. |
| [`zhinkgit/embeddedskills`](https://github.com/zhinkgit/embeddedskills) (`5d61e96` / `f18c747`) | MIT — Copyright (c) 2026 luhao200 | **Design inspiration (no runtime dependency)** | Inspired Keil `.uvprojx`/`.uvproj` XML target/artifact discovery and `UV4` CLI exit-code/log parsing patterns re-implemented independently in `scripts/discover_project.py` and `scripts/keil_build.py`. |

Full verbatim license texts and external toolchain boundaries (SEGGER EULA, Keil MDK, Arm GNU GDB GPLv3) are preserved in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## 2. What We Added (Original Engineering)

### In `firmware-debug-agent` (This Repository)
- **Three-layer config & state isolation**: Vendor-neutral `project.json` / multi-variant `debug/targets/*.json`, machine-private `station.json`, and OS-file-locked `session-record.json` with `FIRMWARE_DEBUG_HOME` resolution.
- **12 stdlib-only Python 3 offline safety scripts (`scripts/`)**: Path confinement, environment bootstrap, dependency & MCP contract checking (`check_dependencies.py`), schema validation, port/toolchain preflight, DWARF + 3-tier symbol trust gating, optional Keil discovery & controlled builds (`BeforeMake`/`AfterMake` blocking), 4-layer ELF32/HEX/BIN Flash image safety checks + LMA byte comparators, cross-process locked session provenance (`record-build` and `record-prebuilt`), and ordinary-file Skill packaging/protected updates.
- **Peer Skill architecture & `L0`–`L3` task tiering**: Decoupled `firmware-debug-workflow` and `firmware-debug-gdb` entry points with explicit `user-owned` / `agent-temporary` serial ownership rules and `TIMEOUT -> UNKNOWN` safety recovery.
- **Independent synthetic example & test suite**: `examples/generic-cm4-demo/`, dual-MCP tool contract fixtures, and 18 offline unit/integration test modules (`128` tests).

### In Companion Fork `jlink-mcp` (`0.8.0-fwdbg.2`)
Built on top of upstream `Klievan/jlink-mcp` `v0.8.0` (48 tools → 49 tools):
1. Single-shot GDB server startup (`maxAttempts=1` default) with unique SEGGER `-log` diagnostics.
2. Explicit `exitPolicy` (`leave-halted` / `leave-running` / `reset`) and ordered `$D` detach preventing accidental `$vKill`.
3. Atomic `gdb_short_halt_experiment` (49th MCP tool) with SEGGER-log halt duration measurement.
4. Safe Cortex-M `DEMCR` Read-Modify-Write disarm preserving `TRCENA` (bit 24), `MON_*`, and `DWT->CYCCNT`.
5. Windows & cross-platform MI `-exec-interrupt` async interrupt (forbidding `proc.kill("SIGINT")` on Windows).
6. Removal of silent GDB respawn, `JLinkExe` fallback, false `"CPU halted"` reporting, and polling `wait()`.

See `FORK_CHANGES.md` inside the companion `jlink-mcp` repository for exact file-level details.
