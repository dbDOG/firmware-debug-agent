# GDB Session Operational Playbook

Detailed operational guidance adapted from `notnameuse/embedded-debug-skill` (`001a30c`, MIT)
for `J-Link MCP` (`0.8.0-fwdbg.2`, 49 tools; local hardware-tested reference
`0.8.0-local.2-rc.1`; compatible upstream baseline `v0.8.0`) across generic ARM
Cortex-M and ELF/AXF targets.

## 1. Pre-Session Environment, Continuity & Symbol Gate

Run offline gates on-demand (`L3` before touching probe hardware; `--project` and `--project-config` are accepted interchangeably for target JSON configs, and conflicting values are rejected):

```bash
python scripts/validate_configs.py --project <profile.json> --station <station_id_or_path>
python scripts/check_station.py --station <station_id_or_path> --project <profile.json> --intent <intent>
python scripts/check_symbols.py --elf <symbolFile> --symbol <entrySymbol> --station <station_id_or_path> --project <profile.json>
```

### 1.1 Pre-Flashed Device Symbol Trust Promotion (`UNTRUSTED_SYMBOLS`)

When the user already flashed the MCU externally (e.g., via Keil IDE) and requests source-level GDB debugging:
1. Verify ELF/AXF (DWARF + SHA-256), MAP/BIN/source, Flash ranges, and architecture offline (`check_symbols.py`).
2. Dynamically verify probe and target config (`list_devices`, `get_config`, `check_station.py`).
3. Obtain explicit Attach/Halt authorization (`confirm-before-halt`), explicitly noting that zero-reset attach still pauses the CPU and runs probe `InitTarget()` (may mutate `DEMCR`).
4. Gate via `session_record.py preflight-gdb --allow-parity-probe` and perform a controlled **zero-reset, zero-flash** attach (`gdb_server_start(maxAttempts=1, seggerLog=true)` -> `gdb_connect`).
5. Read-only verify `VTOR` (`0xE000ED08`), vector table words, and target function machine-code words against the local ELF/AXF.
6. Grade board parity strictly via `check_symbols.py --board-parity-level`:
   - `partial-code-sample` -> **`PARTIALLY_VERIFIED`**: proves **local match ONLY** at sampled addresses/functions (`wholeFirmwareParityProven=false`); NEVER equate local sampling with whole-firmware equivalence!
   - `full-image-verify` (full Flash readback/CRC32/SHA-256) or `trusted-flash-record` -> **`TRUSTED`** (`wholeFirmwareParityProven=true`).
   - On any mismatch -> **STOP immediately; never auto-reflash.**
7. Re-check `session_record.py preflight-gdb --symbol-trust <PARTIALLY_VERIFIED|TRUSTED>` before setting hardware breakpoints or interpreting variables.

Expected checks:
- **DWARF completeness**: `check_symbols.py` checks ELF32 `.debug_info` / `.debug_line` / `.debug_abbrev`
  sections and queries `<gdbPath> -batch -nx <elf> -ex "info line <symbol>"`. Missing GNU GDB returns
  `MISSING_GDB` (exit code `2`) and blocks safe `Preserve Attach` and source-level `Launch`.
- **Artifact integrity**: Record `sha256` from `check_symbols.py` into `session-record.json`.
  File timestamps and sizes do NOT prove target flash matches local symbols.
- **Fault-scene continuity (before `Preserve Attach`)**: Check non-intrusive host evidence (USB PnP
  device presence and arrival/removal timestamps, port occupation, indicator LED / power observations)
  and avoid running standalone `JLink.exe` connects before capture. If continuity cannot be established,
  record `UNKNOWN` instead of claiming a fresh snapshot represents the original fault scene.
- **Port ownership check**: Verify `gdbServer.port` (default `2331`), RTT (`19021`), and SWO (`2332`)
  are not occupied by an external `JLinkGDBServer` or IDE before `gdb_server_start`. Never run blind OS kills.

## 2. Intent Execution Matrices

### 2.1 `Probe Test`

1. Read `station.json` via `FIRMWARE_DEBUG_HOME`.
2. Call `list_devices` -> verify how many probes are attached.
   - If >1 probes exist and `probe.selection == "auto-if-single"`, STOP and ask the user to distinguish probe SN.
   - If `preflight.requireOfficialProbe == false` and `preflight.requireSerialNumber == false`, accept a single
     probe even when serial number is empty or hardware version is non-official.
3. Call `set_device` (and `set_serial_number` only when specified), `get_config`, `check_setup`, `gdb_server_status`.
4. Stop cleanly; do NOT start GDB server, attach GDB, run `gdb_short_halt_experiment`, or flash memory.

### 2.2 `Preserve Attach`

Use to capture a live crash, HardFault, watchdog freeze, or runtime state with zero implicit reset:

1. Gate check: For symbol-assisted capture, `check_symbols.py` MUST NOT report `MISSING_GDB` or `INVALID_ELF`;
   for raw hardware-only capture (`--raw-hardware-only`), omit `elfFile` and never claim source/variable mapping.
2. Obtain explicit safety confirmation if `debug.haltSafetyPolicy` requires user confirmation before halting CPU.
3. Apply runtime config: `set_device`, optional `set_serial_number`, optional `set_svd_path`, optional `set_rtt_address`.
4. Start single-shot owned GDB Server with unique SEGGER log:
   `gdb_server_start(maxAttempts=1, seggerLog=true, logDir=<logsDir>)`.
5. Attach GDB MI client immediately: `gdb_connect(elfFile=<symbolFile>, host=..., port=...)` (omit `elfFile` if raw-only).
   - This sets `useGdb() == true` inside `jlink-mcp` so non-GDB `withPreflight()` / `recover()` resets
     cannot be invoked accidentally.
   - **SEGGER `InitTarget()` caveat**: Even zero-Reset attach executes SEGGER target initialization
     prior to GDB register reads and may set `DEMCR` control bits (`VC_CORERESET` / `TRCENA`) while
     halting the core. Treat pre-attach raw `DEMCR` as `"unknown"` and account for Heisenberg effects
     on `DWT->CYCCNT` loops.
   - If `gdb_connect` fails, call `gdb_server_stop(exitPolicy="leave-halted")` (if started by us) and report
     `BLOCKED`. Never fall back to `snapshot`, `device_info`, `halt`, or `probe_command`.
6. Load symbols ONLY if omitted during `gdb_connect` and symbols are trusted: `gdb_load(elfFile=<symbolFile>, flash=false)`.
7. Capture volatile state before clearing or modifying any target memory:
   - `read_registers` (or `gdb_command("info registers")`) + special regs (`msp`, `psp`, `control`, `primask`, `basepri`, `faultmask`)
   - Fault & debug registers via `read_memory` (`CFSR`, `HFSR`, `DFSR`, `ICSR`, `VTOR`, `DHCSR`, `DEMCR`) or `diagnose_crash`
   - `gdb_backtrace(full=true)` (only when symbols are trusted/loaded)
   - `read_peripheral` / `decode_register` for safe non-destructive MMIO registers (NEVER read pop-on-read FIFOs or clear-on-read status regs blindly)
   - `gdb_command` expressions: `info symbol $pc`, `list *$pc`, `info locals`, `info args`, `x/16wx $sp`
8. Proceed directly to Stage 6 (`TEARDOWN`) using `exitPolicy="leave-halted"` (default safe policy).

### 2.3 `Launch`

Use only when the user explicitly wants reset, breakpoint, stepping, or controlled short-Halt testing:

1. Complete `PRECHECK` and `CONNECT` (`gdb_server_start(maxAttempts=1, seggerLog=true)` -> `gdb_connect`).
2. Establish initial stop state cleanly: `reset(halt=true)` only if reset is explicitly authorized in this Launch flow.
3. Immediately after any reset, run **Post-Reset Cache Invalidation** (Section 4 below).
4. Set breakpoints (`set_breakpoint` or `gdb_command` `break file:line`), run `continue`, confirm via `gdb_wait`,
   inspect locals/expressions/stack, and finish via Stage 6 (`TEARDOWN`).

## 3. Execution Control, Short-Halt Experiment & DWT Resource Discipline

### 3.1 Asynchronous Execution & Stop Confirmation (`gdb_command` + `gdb_wait`)

In `jlink-mcp` (`0.8.0-fwdbg.2` / local hardware-tested `0.8.0-local.2-rc.1`):
- `gdb_connect` enables `set mi-async on` **before** `target remote`.
- `gdb_command` intercepts execution commands (`continue`/`c`, `step`/`s`, `stepi`/`si`, `next`/`n`,
  `nexti`/`ni`, `finish`, `until`, `advance`, `run`/`r`), sends `-exec-continue` in `mi-async` mode,
  and waits up to `timeout` (default `15000` ms) for `*stopped`.
- If the target keeps executing beyond `timeout`, `gdb_command` returns with `stopReason: "running"`
  and flips internal `targetRunning = true`. Any non-host GDB query is rejected while `targetRunning == true`.
- **Mandatory workflow**:
  1. Arm hardware breakpoints (`hbreak`) BEFORE starting `continue` when waiting for an event.
  2. When `gdb_command` returns `running`, either wait via `gdb_wait(timeout=...)` OR pause cleanly via `halt()`.
  3. On Windows, **`proc.kill("SIGINT")` is strictly forbidden** (kills MinGW GDB). `0.8.0-fwdbg.2` /
     `0.8.0-local.2-rc.1` uses MI `-exec-interrupt` (RSP `0x03`) requiring a genuine `*stopped` event while
     preserving the same GDB PID & TCP socket (verified on one Windows + ARM Cortex-M4 + J-Link SWD reference
     bench; still `[Not Hardware Verified]` on other MCUs/hosts or vanilla upstream `v0.8.0`).
  4. Only query locals (`info locals`), expressions (`print expr`), registers (`read_registers`),
     or stack (`gdb_backtrace`) AFTER `*stopped` is confirmed.

### 3.2 Atomic Short-Halt Experiment (`gdb_short_halt_experiment`, `0.8.0-fwdbg.2`)

When measuring or validating whether a live target survives a bounded SWD Halt -> Resume cycle (e.g., active
USB/UART/RTOS communication streams), do NOT stitch `gdb_server_start` -> `gdb_connect` -> `gdb_disconnect`
across multiple LLM turns (multi-turn host latency can turn a 1 s halt into 10+ s and break protocol timers):
- Precondition: GDB server, GDB client, RTT, and telnet proxy must ALL be idle; apply `set_device` / `set_serial_number` first.
- Invoke single-call `gdb_short_halt_experiment(haltBudgetMs=..., inspectProfile="none"|"minimal-core", logDir=..., expectedDevice=..., expectedSpeedKHz=...)`.
- Internal sequence: pre-warms GDB while target runs -> starts single-shot server (`maxAttempts=1`, unique SEGGER `-log`) ->
  attaches immediately -> verifies `DHCSR.S_HALT` -> optional `minimal-core` read only if remaining soft budget >= `minReserveForCleanupMs` ->
  mandatory breakpoint clear + fast word-wide safe RMW `disarmDebugState()` -> `monitor go` -> clean `$D` detach/quit (no `$vKill`/`$k`) ->
  stops server -> parses flushed SEGGER `-log` (`JLINK_Halt -> JLINK_Go/GoEx`).
- Interpret results honestly: `timingGuarantee` is `"best-effort-soft-budget"` (not hard real-time OS guarantee),
  real Halt duration comes strictly from `seggerLog.haltDurationMs`, and `finalMcuState` remains `"unknown"` until
  independently verified by an external channel (such as a local monotonic-clock serial collector).

### 3.3 Cortex-M `DEMCR` / `DWT->CYCCNT` Resource Sharing

Many Cortex-M firmwares enable `DEMCR.TRCENA` (`0xE000EDFC` bit 24) and `DWT_CTRL.CYCCNTENA` (`0xE0001000` bit 0)
to drive microsecond delays or profiling loops via `DWT->CYCCNT` (`0xE0001004`).
- **Hazard**: Any debugger cleanup that writes `DEMCR = 0` (including unpatched upstream `jlink-mcp v0.8.0`
  `clearDebugState()`) disables `TRCENA`, freezing `DWT->CYCCNT` and hanging firmware polling loops after detach.
- **`0.8.0-fwdbg.2` protection**: Safe RMW `disarmDebugState()` clears ONLY `VC_CORERESET` (bit 0) and preserves
  `TRCENA`, `MON_*`, `DWT_CTRL.CYCCNTENA`, and `DWT_CYCCNT`, reporting `demcrState.{preAttachRaw, beforeCleanup, targetValue, afterCleanup, trcenaPreserved, nonOwnedBitsPreserved}`.
- **Audit check**: After `leave-running` or `gdb_short_halt_experiment`, verify `demcrState.trcenaPreserved == true`
  and `demcrState.afterCleanup` retained bit 24 whenever the target firmware uses `DWT->CYCCNT`.

## 4. Reset Cache Invalidation, Vector Checks, and Thumb Alignment

### 4.1 Post-Reset Cache Invalidation
Every `reset` alters CPU PC, SP, core registers, SRAM/peripheral state, and possibly pending interrupts:
1. Discard all earlier register, local-variable, peripheral, and frame observations.
2. Re-read `VTOR` (`0xE000ED08` on Cortex-M) using `read_memory(address="0xE000ED08", length=4)` —
   never hardcode flash base or `VTOR = 0x08000000` (Bootloader + App offsets relocate `VTOR`).
3. Read initial MSP (`VTOR + 0`) and Reset vector (`VTOR + 4`). Verify Reset handler has Thumb LSB bit 0 set (`vec & 1 == 1`),
   and verify stopped `PC` matches `vec & ~1` (within startup prologue bounds).
4. Re-check `xPSR` bit 24 (`T-bit == 1`). Missing Thumb bit causes `INVSTATE` UsageFault immediately on branch.

### 4.2 Vector & Exception Frame Inspection (ARM Cortex-M)
When `diagnose_crash` or manual inspection indicates an exception (`IPSR != 0`):
- Active stack pointer depends on `EXC_RETURN` bit 2 (`LR` in Handler mode: `0xFFFFFFFD`/`0xFFFFFFED` selects `PSP`,
  `0xFFFFFFF9`/`0xFFFFFFE9`/`0xFFFFFFF1` selects `MSP`).
- Hardware exception stack frame word offsets (`+0x00` to `+0x1C`):
  `[R0, R1, R2, R3, R12, LR, ReturnAddress (faulting PC), xPSR]`.
- Always mask `ReturnAddress & ~1` before looking up symbol lines (`gdb_command("list *0x...")`).

## 5. Breakpoint Resource Management & Flash Read-Only Protection

- **Zero-Flash-Write Guard (Mandatory Before `hbreak` / `next` / `step` in Flash)**:
  1. `gdb_command` with `"monitor flash breakpoints = 0"` — disables J-Link FlashBP software patching.
  2. `gdb_command("mem <flash_start> <flash_end> ro")` — marks Flash read-only so GDB refuses `$Z0` and uses hardware breakpoints (`$Z1`) even for temporary stepping breakpoints.
  3. **`gdb_command("set mem inaccessible-by-default off")`** — **mandatory companion command!** Because GDB `mem` switches away from the target XML memory map and defaults to `inaccessible-by-default on`, omitting this blocks SRAM stack unwinding (`0x2000xxxx`) and Cortex-M PPB debug-register cleanup (`0xE000xxxx`, including `DEMCR`/`FPB`/`DWT`).
- MCU FPB/DWT comparator budgets are finite and chip-dependent (typically 4–8 hardware breakpoints,
  2–4 DWT data watchpoints). Do NOT hardcode a fixed chip slot limit.
- Track every session-created breakpoint (`id`, `address`, `symbol`) in `session-record.json`.
- For single breakpoint removal without disarming unrelated comparators mid-session, use:
  - `gdb_command("info breakpoints")`
  - `gdb_command("delete <id>")` or `gdb_command("disable <id>")`
- `clear_breakpoints` halts the CPU, deletes all GDB breakpoints, and runs `disarmDebugState()`
  (safe `DEMCR` RMW in `0.8.0-fwdbg.2`; destructive `DEMCR = 0` in unpatched `v0.8.0`).
- Before setting a breakpoint from a raw vector/function-pointer word, strip the Thumb LSB (`addr & ~1`), and prefer explicit `gdb_command("hbreak *0x...")` over `set_breakpoint` in Flash.

## 6. Timeout, `UNKNOWN` State, and Exception Recovery

1. **Command Timeout (`gdb_command` / `gdb_wait` / `reset`)**:
   - Timeout does NOT guarantee the command failed or rolled back; target state is `UNKNOWN`.
   - Freeze all write/flash/reset actions immediately.
   - Check `gdb_server_status`, try short non-mutating `gdb_wait`, and report exact `UNKNOWN` status if unconfirmed.
2. **GDB Client Crash / Unexpected Disconnect**:
   - Check `gdb_server_status`. If our owned GDB Server process is still alive, reattach with `gdb_connect`
     (zero-reset when target remains under server control). Do NOT call `reset` or `start_debug_session`.
   - Note: `gdb_disconnect` / `gdb_server_stop` detect prior `unexpected_exit` / `remote_lost` and return
     `exitRequestSucceeded: false` with `finalMcuState: "unknown"` instead of masking an unclean disconnect.
3. **Probe / USB Disconnect**:
   - Report disconnect and session state loss clearly; never loop-spawn `JLinkExe` or fallback backends.

## 7. Teardown Sequence, `exitPolicy`, and `DisconnectHandoff`

1. Delete session breakpoints recorded in `operations.breakpointsCreated` using `gdb_command("delete <id>")`.
2. Choose explicit `exitPolicy` (`0.8.0-fwdbg.2` MCP schema):
   - **`leave-halted`** (default safe choice; maps `project.json` `leave-halted` and halted `restore`):
     disconnects RTT client -> halts & verifies `DHCSR.S_HALT` -> clears GDB breakpoints -> runs safe RMW
     `disarmDebugState()` -> detaches (`$D`) + quits cleanly (never `$vKill`/`$k`).
   - **`leave-running`** (maps explicitly approved `resume-with-approval` and running-`restore`):
     completes mandatory halt + breakpoint clear + safe RMW disarm/readback FIRST (aborts `monitor go` if
     cleanup fails!) -> issues non-blocking `monitor go` -> detaches (`$D`) + quits without re-halting.
     (On unpatched upstream `v0.8.0`, `gdb_disconnect`/`gdb_server_stop` take no `exitPolicy`, re-halt CPU,
     and write `DEMCR = 0` — never assume `leave-running` works on vanilla `v0.8.0`!)
   - **`reset`**: forbidden by default (`authorizeReset: true` required), and remains **deferred** in
     `0.8.0-fwdbg.2` (returns `isError: true` before touching target/GDB/probe until post-reset detach &
     power-latch safety are hardware-validated).
3. Call `gdb_disconnect(exitPolicy=...)` — records `DisconnectHandoff` (`policy`, `clean`, `preDetachMcuState`,
   `intendedMcuState`, `demcrState`).
4. If `probeOwner == "jlink-mcp"` and this session started the server, call `gdb_server_stop(exitPolicy=...)`
   with matching (or omitted) `exitPolicy` — switching policy after GDB already detached is rejected.
5. Verify `gdb_server_status` shows stopped and `scripts/check_station.py` shows ports free, then persist
   `session-record.json` (recording `finalMcuState: "unknown"` unless independently verified by UART/hardware).
