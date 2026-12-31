---
name: firmware-debug-gdb
description: >-
  Source-level embedded GDB debugging workflow over J-Link MCP for ARM Cortex-M
  and generic ELF/AXF targets. Use when the user explicitly asks to inspect or
  debug firmware at the source/CPU level: check probe connectivity (Probe Test),
  attach without resetting a live faulted target (Preserve Attach), launch a
  controlled debug session (Launch), set hardware breakpoints or watchpoints,
  step through code, inspect local/global variables, registers, memory,
  peripherals/SVD, unwind crash call stacks, or cleanly end an active GDB
  session and resume the board (leave-running / leave-halted). Do not hijack
  comprehensive log-build-flash-verify troubleshooting loops owned by
  firmware-debug-workflow, do not activate for plain non-embedded C questions,
  and do not silently compile firmware, flash/erase memory, or override board
  safety locks.
---

# Firmware Debug GDB Workflow

Adapted from upstream `notnameuse/embedded-debug-skill` (`001a30c`, MIT) into an
independent, configuration-driven Skill targeting `J-Link MCP` (`0.8.0-fwdbg.2`,
49 tools, derived from `Klievan/jlink-mcp` `v0.8.0` / `ad0c023`, MIT) with
explicit hardware-safety gates, Windows MI async interrupt support, safe `DEMCR`
RMW cleanup, and intent isolation.

## 1. Scope, Peer Boundaries, and Hard Rules

1. **Peer relationship & On-Demand Scope (`L0`–`L3`)**: `firmware-debug-gdb` is a peer to `firmware-debug-workflow`
   for explicit source-level GDB operations (`breakpoints`, `step`/`next`, `backtrace`,
   variables, CPU registers, HardFault attach, SVD peripheral inspection, clean GDB teardown
   `leave-running`/`leave-halted`, and atomic short-Halt experiments). Both self-developed Skills
   target Antigravity CLI (`agy`) workflows and stay separate from shared multi-CLI Skill directories.
   - **L0/L1 Restraint**: Never activate for plain C questions (`L0`) or pure offline source/build inquiries (`L1`).
   - **L2/L3 Discipline**: For read-only `Probe Test` (`L2`), skip unnecessary `check_symbols` / `session_record` bloat. For `Preserve Attach` / `Launch` (`L3`), always run full safety gates — never skip gates to save tool calls.
2. **No silent Build/Flash/Erase**: This Skill inspects and debugs loaded ELF/AXF
   symbols against live targets. It never compiles Keil/GCC projects, calls `flash`,
   calls `erase`, or passes `flash: true` to `gdb_load`. If a user asks for full-chip
   `erase` or flashing (even saying "ignore old configs"), refuse immediately when
   protected ranges (`bootloader` / NV calibration) or Flash Owner boundaries would
   be violated, and route any authorized programming to `firmware-debug-workflow`.
3. **Configuration, Multi-Target Binding & Workspace Confinement**: Never hardcode MCU names,
   probe serial numbers, COM ports, OS drive paths, flash offsets, SRAM addresses, protocol
   commands, or external GDB Server binaries. Bind to an explicit target profile
   (`debug/targets/<profile>.json` when isolated board/role profiles exist, or legacy
   `debug/project.json`) and station config under `FIRMWARE_DEBUG_HOME`. Keep
   `.agents/firmware-debug-env.json` discovery bounded at the firmware workspace root or `.git`,
   reject UNC/traversal/reparse-point escapes, and treat the debugging tool repository read-only.
   - **Multi-MCP Coexistence**: Multiple MCP/CLI processes may coexist (e.g., remote debugging in another terminal). Do NOT equate another MCP process with local probe contention; judge local probe/port availability directly and never preempt or kill another session's processes (cross-process atomic locks are not implemented).
4. **Never fake capabilities, parity, or results**:
   - Never call J-Link MCP tools with unverified arguments. Verify whether the active runtime is
     upstream `v0.8.0` (48 tools), local hardware-tested `0.8.0-local.2-rc.1` (49 tools), or
     public candidate `0.8.0-fwdbg.2` (49 tools) before relying on `gdb_short_halt_experiment`,
     `exitPolicy`, Windows MI async interrupt, or safe `DEMCR` RMW disarm.
   - `J-Link MCP` does not enforce workspace jails, `project.json` address bounds, or cross-variant
     binding internally; preflight scripts and OS workspace sandboxing must enforce them before MCP calls.
   - If GNU GDB (`arm-none-eabi-gdb` / `gdb-multiarch`) is absent, `scripts/check_symbols.py`
     returns `MISSING_GDB` and `Preserve Attach` / source `Launch` MUST stop as `BLOCKED`
     instead of claiming source debugging worked.
   - Separate ELF/DWARF structural validity, current-source build provenance (`STALE_VS_HEAD` / SHA-256),
     and live board Flash parity (`UNTRUSTED` vs `PARTIALLY_VERIFIED` vs `TRUSTED`). Local machine-code
     sampling proves ONLY local match at sampled addresses/functions — never whole-firmware equivalence.
     When `UNTRUSTED`, never claim source-line or variable accuracy; on mismatch, stop immediately and
     never auto-reflash.
   - If a tool timeout or post-detach gap leaves target run state unclear, mark state `UNKNOWN`
     (`finalMcuState: "unknown"`) instead of guessing.

## 2. Configuration and `FIRMWARE_DEBUG_HOME`

Resolve station and session storage using strict priority:

1. Explicit CLI/tool parameter (`--data-home`)
2. Environment variable `FIRMWARE_DEBUG_HOME`
3. Workspace-local `.agents/firmware-debug-env.json` (`firmwareDebugHome` / `defaultStation`, search stops at workspace root or `.git`)
4. Fallback `<USER_HOME>/.firmware-debug`

Subdirectory layout under resolved `FIRMWARE_DEBUG_HOME`:
- `stations/<station>.json` — probe interface, speed, selection policy, tool paths (`gdbPath`, `jlinkInstallDir`, `keilPath`), `preflight` flags
- `sessions/<run-id>.json` — `targetBinding` (workspace, profile config path + SHA-256, Keil `.uvprojx`, `targetName`, `device`, `hardwareRevision`, `imageRole`), bound probe/UART identity, ELF SHA256, `gdbIntent`, `symbolTrustState`, breakpoints created, `final.mcuState`, `probeReleased`
- `logs/` and `tmp/` — captured GDB MI logs, unique SEGGER `-log` files, and transient traces

Templates and validators ship with the Skill package (`<skill-dir>/config/*.example.json`, `<skill-dir>/scripts/<script>.py`; in the source repository, resolve via `config/` and `scripts/`):
- Config templates: `config/project.example.json`, `config/station.example.json`, `config/session-record.example.json`, `config/dependencies.json`
- Helpers: `scripts/firmware_debug_paths.py`, `scripts/init_environment.py`, `scripts/validate_configs.py`, `scripts/check_station.py`, `scripts/check_symbols.py`, `scripts/session_record.py`, `scripts/check_dependencies.py`

## 3. Debugging Intents, Evidence Grading & Safety Traps

Select the intent explicitly from user request or `project.json` `debug.defaultIntent`.
Never silently escalate `Probe Test` -> `Preserve Attach` -> `Launch`.

| Intent | Goal | Allowed Control / Write Ops | Strictly Forbidden |
| --- | --- | --- | --- |
| `Probe Test` | Verify host probe discovery, `JLink` config, and non-destructive status | `list_devices`, `get_config`, `set_device`, `set_serial_number` (when unambiguous), `check_setup`, `gdb_server_status`, `scripts/check_station.py` | `reset`, `flash`, `erase`, `write_memory`, `start_debug_session`, `gdb_short_halt_experiment`, unconfirmed `halt` |
| `Preserve Attach` | Attach to live/faulted CPU preserving RAM, peripherals, and fault registers | Precheck scripts -> continuity check -> user halt/attach approval -> `gdb_server_start(maxAttempts=1, seggerLog=true)` -> `gdb_connect` (`useGdb() == true`) -> optional `gdb_load(..., flash=false)` -> `read_registers`, `read_memory`, `gdb_backtrace`, `diagnose_crash`, `read_peripheral`, `decode_register`, `rtt_read` | `start_debug_session`, `reset`, `flash`, `erase`, `write_memory`, `probe_command`, **ANY non-GDB `withPreflight()` tool BEFORE `gdb_connect` succeeds** |
| `Launch` | Authorized source debugging with breakpoints, stepping, expressions, controlled reset, or authorized short-Halt test | Everything in `Preserve Attach` plus authorized `halt`, `reset(halt=true/false)`, `set_breakpoint`, `gdb_command`, `gdb_wait`, `step`, `resume`, `gdb_short_halt_experiment` (when idle & approved), `write_memory` (explicitly approved only) | Unapproved `flash` / `erase`, `gdb_load(flash=true)`, blind killing of external processes, unapproved `exitPolicy="reset"` |

### Evidence Grading & Fault-Scene Preservation

Classify every diagnostic claim using four explicit grades:
- **`CONFIRMED`**: Direct hardware register, memory, SEGGER `-log`, or protocol byte observation from this unbroken scene.
- **`HIGH_CONFIDENCE`**: Multiple consistent observations correlated with matched source/disassembly.
- **`SUSPECTED`**: Plausible mechanism not yet directly proved on live hardware.
- **`UNKNOWN`**: Unobserved state, pre-attach raw register value, timed-out operation, or post-detach physical MCU state without independent probe.

Before attaching to a faulted board, verify **scene continuity** via non-intrusive host evidence (USB PnP arrival/removal timestamps, port status, user board observations) and avoid extra exploratory `JLink.exe` connects before capture. Never present a rebooted or re-enumerated board as the original fault scene.

### Critical `J-Link MCP` (`0.8.0-fwdbg.2` vs `v0.8.0`) Safety Traps

1. **`withPreflight()` implicit hardware Reset (`recover()`)**: When GDB is not connected
   (`useGdb()` is `false`), non-GDB tools (`snapshot`, `device_info`, `halt`, `read_registers`,
   `diagnose_crash`, `probe_command`) invoke `JLinkBackend.withPreflight()`. If reading `DHCSR`
   fails, `recover()` **stops GDB Server and runs `JLinkExe` `r; halt` (hardware reset)**.
   - In `Preserve Attach`, verify GNU GDB + DWARF first, then run `gdb_server_start` ->
     `gdb_connect` BEFORE reading target state. If `gdb_connect` fails or GDB is absent, STOP
     and report `BLOCKED`.
2. **Non-Reset Attach is NOT zero-side-effect (`SEGGER InitTarget()`)**: Even without Reset,
   `JLinkGDBServerCL` / SEGGER `InitTarget()` can mutate target debug control registers (such as
   `DEMCR` `VC_CORERESET`/`TRCENA`) and halts the core on attach before GDB reads any register.
   - Never assume Attach leaves target state completely unaltered, and never claim post-attach
     `DEMCR` equals pre-attach raw state (`demcrState.preAttachRaw` is always `"unknown"`).
   - If firmware stalls inside a `DWT->CYCCNT` loop, `InitTarget()` may re-enable `TRCENA`
     during attach; account for this Heisenberg effect in root-cause analysis.
3. **Debug Hardware Cleanup & `DEMCR` / `DWT` Resource Protection**:
   - In **`0.8.0-fwdbg.2`** (and local hardware-tested `0.8.0-local.2-rc.1`), `clear_breakpoints`,
     `gdb_disconnect`, `gdb_server_stop`, and `gdb_short_halt_experiment` call safe RMW `disarmDebugState()`:
     disarms FPB/DWT comparators and clears **only** `DEMCR.VC_CORERESET` (bit 0) via Read-Modify-Write,
     strictly preserving `DEMCR.TRCENA` (bit 24), `MON_*`, `DWT_CTRL.CYCCNTENA`, and `DWT_CYCCNT`.
   - In **unpatched upstream `v0.8.0`**, legacy `clearDebugState()` writes `DEMCR = 0` unconditionally,
     disabling `TRCENA` and breaking firmware `DWT->CYCCNT` timing loops after detach. Always check
     MCP version/manifest before expecting `TRCENA` preservation; prefer `gdb_command("delete <id>")`
     for mid-session single breakpoint removal.
4. **`start_debug_session` implicit `resume()`**: Starts server AND resumes CPU, destroying halt/fault
   capture state. Forbidden in `Preserve Attach`.
5. **`probe_command` evicts GDB Server**: Bypasses `useGdb()` and spawns `JLinkExe` via
   `withPreflight()`, evicting active GDB Server sessions. Never use while GDB is attached.
6. **External probe lock blindness & Multi-MCP Coexistence**: `gdb_server_status` tracks only this
   MCP server's child process (plus `lastStartDiagnostics`), not external Keil uVision / other
   `JLinkGDBServer` / Serial Agent flash processes. Run `scripts/check_station.py` first; never
   force-kill unknown processes or mistake a remote-only MCP process for local probe contention.
7. **Flash Read-Only Protection (`mem ... ro` + `inaccessible-by-default off`)**: When using
   `gdb_command("mem <flash_start> <flash_end> ro")` + `monitor flash breakpoints = 0` to block
   software breakpoints (`$Z0`) in Flash, GDB switches from the target XML map to user-defined regions
   and defaults to `set mem inaccessible-by-default on`, which blocks SRAM stack unwinding and
   `0xE000xxxx` PPB debug-register cleanup. **Always pair `mem <flash_start> <flash_end> ro` with
   `gdb_command("set mem inaccessible-by-default off")`** so Flash stays strictly read-only while
   SRAM, peripherals, and PPB remain accessible.
8. **SEGGER Windows versioned folders & `gdb_load(flash=false)` pause**: Configure `station.json`
   `tools.jlinkInstallDir` for `JLink_V*`; note `gdb_load(flash=false)` pauses a running target
   before loading symbols, so neither `gdb_connect` nor `gdb_load` is allowed in `Probe Test`.

## 4. Six-Stage Debugging Lifecycle

Follow all stages in order; see `references/gdb-session.md` and `references/tool-capabilities.md`
for exact schemas, edge cases, and atomic short-Halt usage.

### Stage 1 — `PRECHECK` (Offline First, Zero Side Effects)

1. Resolve `FIRMWARE_DEBUG_HOME`, bind explicit target profile (rejecting omitted `--project` / `--project-config` when
   `debug/targets/*.json` exists with `AMBIGUOUS_TARGET_PROFILE`; passing conflicting values for `--project` and `--project-config` is rejected with `PROJECT_ARG_CONFLICT`), and run:
   - `python scripts/validate_configs.py --project <profile.json> --station <station_id_or_path>` (`--project-config` accepted as alias)
   - `python scripts/check_station.py --station <station_id_or_path> --project <profile.json> --intent <intent>`
   - `python scripts/session_record.py --json create --workspace <repo> --project <profile.json> --station <station_id_or_path> --intent <intent> [--session-id <id>]`
2. Check probe/serial ambiguity policy: accept non-official probes / missing SN when configured and
   unambiguous; STOP when `list_devices` finds >1 probes without distinct `serialNumber`.
3. For `Preserve Attach` or `Launch` with symbols, run **3-Layer Symbol Trust & Pre-Flashed Device Promotion**:
   - `python scripts/check_symbols.py --elf <symbolFile> --symbol <entrySymbol> --station <station_id_or_path> --project <profile.json> --workspace <repo> --session <id> [--board-parity-level none|partial-code-sample|full-image-verify|trusted-flash-record] [--require-trusted] --json`
   - `python scripts/session_record.py --json preflight-gdb --session <id> --project <profile.json> --workspace <repo> --symbol-trust <TRUSTED|PARTIALLY_VERIFIED|UNTRUSTED> [--allow-parity-probe] [--raw-hardware-only]`
   - **Pre-Flashed Board Flow (`UNTRUSTED_SYMBOLS` when user already flashed via IDE)**:
     1) Verify ELF/AXF (DWARF + SHA-256), MAP/BIN/source, Flash bounds, and target architecture offline.
     2) Dynamically verify probe & target config (`list_devices`, `get_config`, `check_station.py`).
     3) Obtain explicit user Attach/Halt authorization (disclosing that zero-reset attach pauses CPU and runs `InitTarget()` — never zero-side-effect).
     4) Gate with `session_record.py preflight-gdb --allow-parity-probe` and perform controlled **zero-reset, zero-flash** attach (`gdb_server_start` -> `gdb_connect`).
     5) Read-only verify `VTOR` (`0xE000ED08`), vector table, and target function Flash machine-code words against local ELF/AXF.
     6) Promote trust strictly according to evidence grade via `check_symbols.py --board-parity-level`:
        - `partial-code-sample` -> **`PARTIALLY_VERIFIED`** (proves ONLY local sampled match, NOT whole-firmware equivalence; permits scoped breakpoints/locals at verified addresses with explicit disclosure);
        - `full-image-verify` (full Flash readback/CRC32/SHA-256) or `trusted-flash-record` -> **`TRUSTED`** (whole-firmware parity proven);
        - Any mismatch -> **STOP immediately; forbid automatic reflashing!**
     7) Re-run `session_record.py preflight-gdb --symbol-trust <PARTIALLY_VERIFIED|TRUSTED>` before setting hardware breakpoints or interpreting variables.
   - Stop cleanly on `MISSING_GDB` (exit code 2) or `MISSING_DWARF` for source-level sessions.
4. Safety confirmation gate: For actuators/motors/heaters/power stages (`debug.haltSafetyPolicy`), obtain
   explicit user confirmation before any `halt`, `gdb_server_start`, or `gdb_short_halt_experiment`.

### Stage 2 — `CONNECT`

- Apply runtime bindings via MCP: `set_device`, optional `set_serial_number`, optional `set_svd_path`,
  optional `set_rtt_address`.
- **Single-probe owner check**: Confirm Keil/Serial Agent is not simultaneously flashing the same probe,
  and verify `gdb_server_status` + `check_station.py` show ports (`2331`, `19021`, `2332`) free.
- Start owned single-shot server: `gdb_server_start(maxAttempts=1, seggerLog=true, logDir=...)`, then
  attach GDB MI client (`gdb_connect(elfFile=..., host=..., port=...)`). Omit `elfFile` for raw hardware-only
  snapshots; call `gdb_load(elfFile=..., flash=false)` only if symbols were not passed to `gdb_connect`.
- For atomic short-Halt impact checks where the server/GDB/RTT/telnet are all idle, prefer single-call
  `gdb_short_halt_experiment` (see `references/gdb-session.md` §3.2) instead of multi-turn attach/resume.
- Update `session-record.json`: `operations.probeOwner = "jlink-mcp"`, `operations.gdbConnected = true`.

### Stage 3 — `CAPTURE` (Volatile State Before Any Stepping/Reset)

Before mutating breakpoints, registers, or stepping:
1. Inspect core registers (`read_registers` / `gdb_command("info registers")`), recording `pc`, `sp`/`msp`/`psp`, `lr`, `xpsr`, `control`, `primask`.
2. Verify Thumb / vector alignment: check `xPSR` Thumb bit (`T` bit `0x01000000`), inspect `VTOR` (`0xE000ED08`),
   and mask `& ~1` when inspecting instruction addresses from vectors.
3. Capture call stack (`gdb_backtrace(full=true)`), source frame (`info symbol $pc`, `list *$pc`), and
   if faulted (`IPSR != 0` or fault suspected), run `diagnose_crash` while `useGdb()` is `true`.
4. Optionally inspect safe SVD registers (`list_peripherals`, `read_peripheral`, `decode_register`) — avoid
   MMIO registers with read-clear/pop side effects (e.g., RX FIFOs, status-pop registers) — and optional `rtt_read`.

### Stage 4 — `DEBUG` (Source-Level Control & Resource Discipline)

See `references/gdb-session.md` for full details:
1. **Asynchronous Run + Stop Confirmation**: Execution commands (`continue`, `step`, `next`, `finish`, `until`)
   via `gdb_command` wait up to `timeout` (default `15000` ms) for `*stopped`. If `stopReason: "running"`
   (`targetRunning=true`), call `gdb_wait(timeout=...)` and confirm `*stopped` BEFORE inspecting variables, registers, or stacks.
2. **Windows MI Async Interrupt (`0.8.0-fwdbg.2` / `0.8.0-local.2-rc.1`)**:
   - Windows `proc.kill("SIGINT")` is **strictly forbidden** (it terminates Windows MinGW GDB).
   - In `0.8.0-fwdbg.2` / local hardware-tested `0.8.0-local.2-rc.1`, `GDBClient` enables `set mi-async on`
     **before** `target remote`, runs `-exec-continue`, and interrupts via MI `-exec-interrupt` (RSP `0x03`)
     requiring a real `*stopped` event on the same GDB PID & TCP connection (verified on a single Windows +
     ARM Cortex-M4 + J-Link SWD reference bench; unverified on other MCUs/hosts or vanilla upstream `v0.8.0`).
3. **Flash-Safe Hardware Breakpoints & Stepping**:
   - Disable FlashBP (`monitor flash breakpoints = 0`), protect Flash read-only (`mem <flash_start> <flash_end> ro`),
     and **pair with `set mem inaccessible-by-default off`** so SRAM stack unwind and `0xE000xxxx` PPB cleanup stay accessible.
   - Use explicit `hbreak *<addr>` (masked Thumb LSB `addr & ~1`), verify `info breakpoints` shows `hw breakpoint`,
     and record session breakpoints in `operations.breakpointsCreated`. Delete superseded breakpoints cleanly via
     `gdb_command("delete <id>")`.
4. **Post-Reset Stale Cache Invalidation** (authorized `Launch` only): After any `reset`, discard cached registers,
   variables, frames, and peripheral reads; re-read `VTOR`, MSP/Reset vectors, `PC`, and `xPSR` Thumb bit.

### Stage 5 — `VERIFY` & Anomaly Recovery

- Confirm root cause with graded evidence (`CONFIRMED` / `HIGH_CONFIDENCE` / `SUSPECTED` / `UNKNOWN`) and matched
  symbol parity (`symbolTrustState == "TRUSTED"` for source/variable claims).
- **Timeout -> `UNKNOWN` State Protocol**: If `gdb_command`, `gdb_wait`, `reset`, or attach times out, mark state
  `UNKNOWN`, freeze destructive/write actions, inspect passively (`gdb_server_status`, short `gdb_wait`), and report clearly.
- **Disconnect Recovery**: If GDB child exits while owned server stays alive, reconnect cleanly via `gdb_connect`
  without `reset`; if USB/probe drops, stop loops and report session loss.

### Stage 6 — `TEARDOWN` (Mandatory 5-Step Exit)

Execute unconditionally when ending or aborting a session:
1. **Breakpoint cleanup**: Delete session breakpoints recorded in `breakpointsCreated` via `gdb_command("delete <id>")`
   (note: `gdb_disconnect` / `gdb_server_stop` also clear GDB breakpoints and run safe RMW `disarmDebugState()`).
2. **Apply explicit `exitPolicy`** (`0.8.0-fwdbg.2` MCP argument + `project.json` logical policy mapping):
   - `leave-halted` (default safe choice after fault/capture): halts/verifies stop, clears breakpoints & disarms
     debug hardware with safe `DEMCR` RMW, detaches (`$D`) + quits without `$vKill`/`$k`.
   - `leave-running` (maps approved `resume-with-approval` / running-`restore` intents): completes mandatory cleanup +
     safe `DEMCR` RMW FIRST (aborts resume if cleanup fails), issues non-blocking `monitor go`, then detaches (`$D`)
     without re-halting. Note: verify `demcrState.trcenaPreserved` when target firmware uses `DWT->CYCCNT`.
   - `reset`: forbidden by default; requires explicit `authorizeReset: true`, AND remains **deferred** in
     `0.8.0-fwdbg.2` pending hardware verification of post-reset detach & power-latch safety (rejected without mutating target).
   - **Honest post-exit state**: Both `leave-halted` and `leave-running` return `finalMcuState: "unknown"`
     (`finalMcuStateConfirmed: false`) because physical execution after detach requires independent observation.
3. **Disconnect GDB**: Call `gdb_disconnect(exitPolicy=...)` (records `DisconnectHandoff` for server stop;
   cannot retrospectively change policy on `gdb_server_stop` without live GDB).
4. **Release probe / stop owned server**: Call `gdb_server_stop(exitPolicy=...)` ONLY for servers started by
   this session (`probeOwner == "jlink-mcp"`). Never kill external servers blindly.
5. **Verify release & persist evidence**: Confirm `gdb_server_status` shows stopped and `scripts/check_station.py`
   shows ports released. Persist `final.mcuState`, `final.exitPolicyApplied`, `final.probeReleased`, and
   `final.breakpointsCleared` in `<FIRMWARE_DEBUG_HOME>/sessions/<run-id>.json`.

## 5. Verification Status Disclosure Rules (Match User Language)

In every summary back to the user, match the user's language (English replies use English labels; Chinese replies use Chinese labels — do not mix Chinese tags into English answers) and clearly separate:
- `[Offline Verified / Source Checked]` / `[已源码核对 / 离线检查通过]`: checks run against local files, schemas, or offline ELF metadata
- `[Hardware Verified (Scoped Bench)]` / `[已真机验证（限定范围）]`: capabilities confirmed on physical hardware with explicit MCU/probe/OS scope (never generalize a single reference bench to all MCUs/hosts, and never treat a newly rebuilt public candidate binary as automatically hardware-tested)
- `[Not Hardware Verified]` / `[未真机验证]`: any unverified MCU/host, `exitPolicy="reset"`, multi-probe contention, or physical target state not observed on hardware in scope.
