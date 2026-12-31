# Firmware Debug Agent — Repository Agent Guidelines

> This file defines working rules for AI Agents developing or testing the `firmware-debug-agent` repository itself. It does **not** grant permission to connect, halt, reset, or flash physical hardware.

## 1. Architecture Boundaries

1. **Two Independent MCP Servers (No Relay MCP)**:
   - `Serial Agent MCP`: unmodified upstream server for UART communication, log capture, and supported Keil build/flash flows.
   - `J-Link MCP`: compatible with upstream `Klievan/jlink-mcp` `v0.8.0` (48 tools) and companion MIT fork `0.8.0-fwdbg.2` (49 tools: single-shot startup diagnostics, safe `exitPolicy`, `gdb_short_halt_experiment`, safe `DEMCR` RMW disarm, Windows MI async interrupt). Neither MCP is copied into this repository.
2. **Peer Skill Model**:
   - `skills/firmware-debug-workflow/` — comprehensive troubleshooting, evidence-lifetime routing, and `Build -> Flash -> Verify` closed loop.
   - `skills/firmware-debug-gdb/` — explicit source-level GDB debugging (`Probe Test` / `Preserve Attach` / `Launch`) and safe teardown.
   - Both Skills are peers under the Agent; neither programmatically invokes the other. Upstream reference Skills (`embedded-debugging`, `serialagent-skill`) remain independent.
3. **Vendor-Neutral & Portable**:
   - Never hardcode MCU part numbers, probe serial numbers, COM ports, OS drive paths, or proprietary Flash maps in `skills/`, `scripts/`, `config/`, or `tests/`.

## 2. Configuration & Runtime Storage Separation

- **Project config** (`debug/project.json` or multi-variant `debug/targets/<profile>.json`): MCU, architecture, image role, build Target, ELF/AXF, Flash allowed/protected ranges.
- **Station config** (`<FIRMWARE_DEBUG_HOME>/stations/<station>.json`, machine-private): probe interface, speed, optional serial number, UART identity, host tool paths.
- **Session record** (`<FIRMWARE_DEBUG_HOME>/sessions/<run-id>.json`, runtime audit trail): target binding, build SHA-256 linkage, probe/flash ownership, breakpoints, `final.mcuState`.
- **`FIRMWARE_DEBUG_HOME` resolution priority**: explicit `--data-home` > `FIRMWARE_DEBUG_HOME` env > workspace `.agents/firmware-debug-env.json` (bounded at `.git`) > `<USER_HOME>/.firmware-debug`.

## 3. Hardware Safety & Verification Discipline

- Always separate offline verification (`[离线验证通过]`) from physical board validation (`[未真机验证]`).
- Treat `TIMEOUT` as `UNKNOWN` state; freeze write/flash/reset actions until passive evidence confirms real status.
- Require explicit user authorization and physical load isolation before any `halt`, `reset`, `flash`, `erase`, or `write_memory` on real hardware.
- Run `python -B -m unittest discover -s tests -v` after any modification and keep all files free of machine-private paths and trailing whitespace.
