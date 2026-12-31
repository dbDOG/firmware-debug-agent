# Usage Guide

## 1. Choosing the Right Entry Skill & On-Demand Task Tiering (`L0`–`L3`)

`firmware-debug-workflow` and `firmware-debug-gdb` are **peer Skills**:

- Use **`firmware-debug-workflow`** for end-to-end debugging: unknown board faults, UART/RTT vs SWD evidence routing, multi-layer root-cause diagnosis, minimal code fixes, and single-owner `Build -> Flash -> Verify`.
- Use **`firmware-debug-gdb`** directly for explicit source-level GDB sessions: `Probe Test`, zero-reset `Preserve Attach`, authorized `Launch` (hardware breakpoints, stepping, locals/globals, backtraces, CMSIS-SVD peripheral inspection), or atomic short-Halt resilience checks.

Both Skills apply **on-demand task tiering** so lightweight questions stay fast without relaxing `L3` hardware gates:
- **`L0` (Code Q&A / Technical Concepts)**: Answer directly; do not trigger hardware preflight or probe/port enumeration.
- **`L1` (Offline Project / Config / Build Analysis)**: Read only requested files or run the minimum relevant offline script; do not open COM ports or start GDB.
- **`L2` (Controlled Read-Only / Serial Triage)**: Check serial status and troubleshoot UART directly; do not expand to SWD/GDB unless serial evidence justifies it. Follow strict serial ownership rules (`user-owned` vs `agent-temporary`).
- **`L3` (Halt / Breakpoint / Step / Reset / Flash / Erase)**: Full configuration, symbol trust, target identity, safety-gate, and authorization checks remain mandatory.

## 2. Standard Offline Preflight Commands & Unified CLI Flags

All JSON-config scripts (`validate_configs.py`, `check_station.py`, `check_symbols.py`, `check_flash_image.py`, `session_record.py`) accept **`--project` and `--project-config` interchangeably** for the target debug profile JSON, and fail immediately with `PROJECT_ARG_CONFLICT` (exit code `2`) if both are supplied with different paths.

Keil build scripts (`discover_project.py`, `keil_build.py`) keep the two flags strictly distinct: `--project` selects the Keil `.uvprojx`/`.uvproj` file (rejecting `.json` with `INVALID_KEIL_PROJECT_ARG`), while `--project-config` selects the target debug profile JSON.

```bash
# 1. Validate project profile, station config, and session schema
python -B scripts/validate_configs.py \
  --project "<debug/targets/profile.json>" \
  --station "<station_id_or_path>" --json

# 2. Inspect host toolchains and verify GDB/RTT/SWO ports (2331/19021/2332) are free
python -B scripts/check_station.py \
  --station "<station_id_or_path>" \
  --project-config "<debug/targets/profile.json>" \
  --intent preserve-attach --json

# 3. Verify ELF/AXF DWARF sections, SHA-256, and 3-tier symbol trust
python -B scripts/check_symbols.py \
  --elf "<path/to/app.axf>" \
  --symbol main \
  --station "<station_id_or_path>" \
  --project "<debug/targets/profile.json>" \
  --workspace "<firmware_repo>" --json

# 4. Create a locked session bound to one workspace and one target profile
python -B scripts/session_record.py --json create \
  --workspace "<firmware_repo>" \
  --project "<debug/targets/profile.json>" \
  --station "<station_id_or_path>" \
  --intent preserve-attach
```

## 3. Keil Discovery, Controlled Build, and Flash Image Gates

```bash
# Discover Keil .uvprojx/.uvproj targets and user programs (BeforeMake/AfterMake)
python -B scripts/discover_project.py \
  --workspace "<firmware_repo>" \
  --project-config "<debug/targets/profile.json>" --json

# Controlled local Keil build (blocks user programs unless --allow-user-prog)
python -B scripts/keil_build.py \
  --workspace "<firmware_repo>" \
  --project-config "<debug/targets/profile.json>" \
  --station "<station_id_or_path>" --timeout 300 --dry-run --json

# 4-layer offline Flash image safety gate (ownership, markers, SHA-256, load ranges, Bootloader lock)
python -B scripts/check_flash_image.py \
  --image "<path/to/app.hex>" \
  --project "<debug/targets/profile.json>" \
  --workspace "<firmware_repo>" --json

# Gate flash progression through locked session state
python -B scripts/session_record.py --json preflight-flash \
  --session "<session_id>" \
  --project "<debug/targets/profile.json>" \
  --workspace "<firmware_repo>" \
  --flash-owner serial-agent-keil
```

## 3.1 External Prebuilt ELF/HEX/BIN Without Keil

If you already compiled your firmware in another IDE/toolchain (GCC/CMake, Makefile, EIDE, etc.) and **do not have `Keil MDK (µVision / UV4.exe)` installed**, you can still use `J-Link MCP` safely through the decoupled prebuilt flow (GCC/CMake/EIDE auto-build is **not** built-in).

Example `debug/project.json` (no Keil project required):

```json
{
  "schemaVersion": 2,
  "projectId": "external-demo-app",
  "target": {
    "device": "YOUR_MCU_DEVICE",
    "architecture": "cortex-m4"
  },
  "build": {
    "system": "external",
    "projectFile": "CMakeLists.txt",
    "imageRole": "app",
    "symbolFile": "build/app.elf",
    "flashArtifact": "build/app.hex"
  },
  "flash": {
    "owner": "jlink-mcp",
    "allowedRanges": [{ "name": "app_flash", "start": "0x08004000", "size": "0x0007C000" }],
    "protectedRanges": [{ "name": "bootloader", "start": "0x08000000", "size": "0x00004000" }],
    "requireVerify": true
  },
  "evidence": { "channels": ["uart", "gdb"], "prefer": ["uart"] },
  "debug": {
    "defaultIntent": "preserve-attach",
    "allowAutoReset": false,
    "haltSafetyPolicy": "confirm-before-halt",
    "exitPolicy": "leave-halted"
  }
}
```

Copy-paste offline validation, registration, and preflight commands (PowerShell / Bash):

```powershell
# 1. Confirm Standard profile passes without Keil (OPTIONAL / NOT_INSTALLED)
python -B scripts/check_dependencies.py --profile standard --json

# 2. Validate image load addresses & protected ranges (skips Keil XML binding for non-Keil build.system)
python -B scripts/check_flash_image.py --image "build/app.hex" --project "debug/project.json" --workspace "." --json

# 3. Create a bound session (flash owner = jlink-mcp)
python -B scripts/session_record.py --json create --workspace "." --project "debug/project.json" --station "<station_id>" --intent launch

# 4. Register prebuilt ELF + HEX with loadable-byte consistency check (does NOT mark flashed or TRUSTED!)
python -B scripts/session_record.py --json record-prebuilt --session "<session_id>" --workspace "." --project "debug/project.json" --elf "build/app.elf" --flash-artifact "build/app.hex" --build-source "external-ide"

# 5. Gate flashing (blocked without explicit --user-authorized!)
python -B scripts/session_record.py --json preflight-flash --session "<session_id>" --workspace "." --project "debug/project.json" --flash-owner jlink-mcp --user-authorized
```

For raw `.bin` images, also pass `--base-address 0x08004000` to both `check_flash_image.py` and `record-prebuilt`.

## 4. Pre-Flashed Device Symbol Trust Flow (`UNTRUSTED` -> `PARTIALLY_VERIFIED` / `TRUSTED`)

When firmware was already flashed externally (e.g. via Keil uVision) and you want source-level debugging without reflashing:

1. Run offline `scripts/check_symbols.py` against the local `.axf`/`.elf` (default `--board-parity-level none` -> `UNTRUSTED`).
2. Confirm probe/target identity dynamically and obtain explicit user authorization for zero-reset SWD Attach/Halt (disclosing that Attach pauses CPU execution and runs SEGGER `InitTarget()`).
3. Gate the read-only parity probe with `scripts/session_record.py --json preflight-gdb --session "<id>" --project "<profile.json>" --workspace "<repo>" --symbol-trust UNTRUSTED --allow-parity-probe`.
4. Attach with zero Reset and zero Flash, then read-only verify `VTOR` and target Flash bytes against the local ELF/BIN.
5. Re-evaluate honestly:
   - Local code-region match ONLY: `--board-parity-level partial-code-sample` -> `PARTIALLY_VERIFIED` (`scopedSourceInspectionAllowed: true`, `wholeFirmwareParityProven: false`).
   - Full Flash comparison or verified same-session flash record: `--board-parity-level full-image-verify` -> `TRUSTED`.
   - Mismatch: **STOP and report**; never auto-reflash.

## 5. Safe Source-Level GDB Workflow Summary

1. **Precheck**: Confirm `check_symbols.py` reports valid DWARF and establish `TRUSTED` or scoped `PARTIALLY_VERIFIED` board parity.
2. **Connect (Symbols Only)**: Start a single-shot server (`gdb_server_start(maxAttempts=1, seggerLog=true)`) and attach (`gdb_connect(elfFile=...)`, or `gdb_load(elfFile=..., flash=false)`). Never use `flash=true` during read-only inspection.
3. **Hardware Breakpoints Only in Flash**: Protect Flash from software breakpoints (`$Z0`) while keeping SRAM/MMIO/CoreDebug readable:
   - `gdb_command("monitor flash breakpoints = 0")`
   - `gdb_command("mem <flash_start> <flash_end> ro")`
   - `gdb_command("set mem inaccessible-by-default off")`
   - `gdb_command("set breakpoint auto-hw on")`
   - Use explicit `gdb_command("hbreak *<addr_even>")` at verified Thumb addresses (`addr & ~1`).
4. **Teardown**: Delete session breakpoints, verify `info breakpoints` is empty, exit using explicit `exitPolicy` (`leave-halted` or authorized `leave-running`), verify `demcrState.trcenaPreserved == true` when firmware uses `DWT->CYCCNT`, and confirm probe/ports are released.

## 6. Serial Port Ownership & Multi-MCP Coexistence

- **Serial ports**: Always check `get_serial_status` before calling `connect_serial`. Never silently close a `user-owned` port that was already connected; always release an `agent-temporary` port after reading/triaging (including timeout/error/CRC/cancel paths) unless the user explicitly requested continuous monitoring.
- **Multiple MCP instances**: Running multiple Agent terminals/MCP instances is allowed; evaluate local vs remote hardware independently and never preempt an active probe or COM session.
