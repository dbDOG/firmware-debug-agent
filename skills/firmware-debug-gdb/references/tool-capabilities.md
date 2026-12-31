# J-Link MCP (`0.8.0-fwdbg.2`, 49 Tools) Capability & Safety Reference

Source-verified mapping for `firmware-debug-gdb` against public candidate fork
`jlink-mcp` `0.8.0-fwdbg.2` (49 registered tools, derived from `Klievan/jlink-mcp`
`v0.8.0`, commit `ad0c023946ee5400bf5a87f739bef0595cccef97`, MIT; corresponding local
hardware-tested reference build `0.8.0-local.2-rc.1`). Where behavior differs from
unpatched upstream `v0.8.0` (48 tools), versions are marked explicitly.

## 1. Legacy Dependency Replacement Map

| Legacy Pattern | Replaced By (`firmware-debug-gdb` + `J-Link MCP`) | Notes |
| --- | --- | --- |
| Toolchain / path scripts hardcoded to one vendor | `station.json` (`FIRMWARE_DEBUG_HOME/stations/`) + `scripts/check_station.py` | Supports configurable `gdbPath`, `jlinkInstallDir` (incl. `JLink_V*`), `keilPath` |
| Batch line check (`info line main` only) | `scripts/check_symbols.py` (`--elf --symbol --station`) | Pure-Python ELF32 DWARF + SHA256 inspection + explicit `MISSING_GDB` when GNU GDB absent |
| Separate external GDB Server daemon scripts | `gdb_server_start` / `gdb_server_stop` / `gdb_server_status` | Single owned server lifecycle with `maxAttempts=1`, unique SEGGER `-log`, and diagnostics |
| Dedicated third-party GDB MCP bridge | `gdb_connect` / `gdb_load` / `gdb_command` / `gdb_wait` / `gdb_backtrace` / `gdb_disconnect` / `gdb_short_halt_experiment` | Direct MI2 integration + atomic short-Halt experiment over `J-Link MCP` |
| Chip-specific peripheral freeze / register scripts | `set_svd_path` + `list_peripherals` / `read_peripheral` / `decode_register` | SVD-driven register decoding; zero fixed chip register tables |

## 2. Source-Verified Tool Catalog (49 Tools) & Side-Effect Guards

### 2.1 Discovery & Configuration Tools (8 Tools)

| Tool | Parameters | Behavior & Side Effects | Intent Rules |
| --- | --- | --- | --- |
| `list_devices` | `{}` | Runs `JLink.exe ShowEmuList` (10s timeout) | Safe in all intents (`PRECHECK`) |
| `search_devices` | `{ query: string, limit?: number }` | Queries `ExpDevList` (`autoconnect: false`, limit 1..100, def 40) | Safe in all intents |
| `set_device` | `{ device: string }` | Sets target MCU string in MCP runtime memory only | Required before `check_setup` / `gdb_server_start` |
| `set_serial_number` | `{ serialNumber: string }` | Sets probe SN (`""` clears); optional for single non-official probe | Only set when needed or configured |
| `set_svd_path` | `{ path: string }` | Loads `.svd` / `.svd.gz` descriptor for SVD decoding | Safe read-only setup |
| `set_rtt_address` | `{ address: string }` | Sets hex `_SEGGER_RTT` control block address | Optional non-intrusive config |
| `get_config` | `{}` | Returns runtime `{ probe, displayName, device, deviceConfigured, serialNumber, supportsRTT, gdbServer }` | Safe in all intents |
| `check_setup` | `{}` | Checks J-Link binary + connected probe count + device; blocks if >1 probes without SN | Safe read-only check |

### 2.2 GDB Server, GDB MI Session & Atomic Short-Halt Tools (10 Tools)

| Tool | Parameters (`0.8.0-fwdbg.2`) | Behavior, Return Shape & Upstream `v0.8.0` Diff | Intent & Safety Notes |
| --- | --- | --- | --- |
| `gdb_server_start` | `{ maxAttempts?: 1..5, seggerLog?: boolean, logDir?: string }` | Starts `JLinkGDBServerCL` (`-device`, `-if`, `-speed`, `-port`, `-RTTTelnetPort`, `-SWOPort`, `-vd`, `-noir`, `-LocalhostOnly 1`, optional unique `-log`; default `maxAttempts=1`). Upstream `v0.8.0` accepted `{}` only. Halts core on attach and runs SEGGER `InitTarget()`. | Confirm halt safety first (`debug.haltSafetyPolicy`); keep `maxAttempts=1`; forbidden in `Probe Test` |
| `gdb_server_status` | `{}` | Returns `{ probeState, rtt, telnetProxy, lastStartDiagnostics?, gdbServerRecentOutput? }` | Tracks MCP-owned process only; does NOT detect external Keil/other `JLinkGDBServer` -> pair with `check_station.py` |
| `gdb_connect` | `{ elfFile?: string, host?: string, port?: number }` | Auto-starts GDB Server if stopped, spawns `<gdbPath> --interpreter=mi2 --quiet --nx [elfFile]`, enables `set mi-async on` **before** `target remote` (in `0.8.0-fwdbg.2+`; earlier builds sent it after attach); sets `useGdb() = true` | **Mandatory first attach step in `Preserve Attach`** before reading registers/crash state |
| `gdb_load` | `{ elfFile: string, flash?: boolean }` | Runs `file <elfFile>` when `flash` is `false` (pauses running target cleanly via MI `-exec-interrupt` when `mi-async` is active); runs GDB `load` when `flash: true`; explicitly reports `Symbols NOT loaded` on failure | **Always keep `flash: false` in `firmware-debug-gdb`** |
| `gdb_command` | `{ command: string, timeout?: number }` | Serialized GDB MI queue (def timeout `15000` ms, `allowReconnect: false` in `0.8.0-fwdbg.2+`). Run cmds dispatch `-exec-continue` in `mi-async` mode and return `stopReason: "running"` if no `*stopped` arrives within `timeout` | Wait via `gdb_wait` or pause via `halt` before querying target while `targetRunning == true` |
| `gdb_wait` | `{ timeout?: number }` | Event-driven stop wait with continuous process/session/remote liveness checks (def `30000` ms); returns `isError: true` immediately if GDB exits or remote drops instead of misreporting `running` | Treat persistent timeout or crash as `UNKNOWN` state; do NOT auto-reconnect |
| `gdb_backtrace` | `{ full?: boolean }` | Runs GDB `bt` or `bt full` (requires stopped GDB target); checks frame `#0` for unresolved `??` | Safe read-only capture once halted |
| `gdb_disconnect` | `{ exitPolicy?: "leave-halted"\|"leave-running"\|"reset", authorizeReset?: boolean, resetHalt?: boolean }` | Returns `ExitOutcome` JSON (`exitRequestSucceeded`, `preDetachMcuState`, `intendedMcuState`, `finalMcuState: "unknown"`, `demcrState`, `gdbDetached`, `gdbProcessExited`, `warnings`, `errors`, `steps`; `isError: true` on failure/rejection) and saves `DisconnectHandoff`. Runs safe RMW `disarmDebugState()` (preserves `TRCENA`/`DWT`) and `$D` detach without `$vKill`/`$k`. Upstream `v0.8.0` accepted `{}` only and ran legacy `clearDebugState()` (`DEMCR=0`, re-halted). | Teardown Step 3; `reset` forbidden by default and currently **deferred** even with `authorizeReset: true` |
| `gdb_server_stop` | `{ exitPolicy?: "leave-halted"\|"leave-running"\|"reset", authorizeReset?: boolean, resetHalt?: boolean }` | Same `ExitOutcome` + `serverStopped` / `probeReleased`. Consumes clean `DisconnectHandoff` if GDB already detached cleanly (rejects retrospective policy change without live GDB), disconnects RTT, stops owned server process and waits for exit. | Teardown Step 4; ONLY call when `probeOwner == "jlink-mcp"` |
| `gdb_short_halt_experiment` | `{ haltBudgetMs?, inspectProfile?, logDir?, expectedDevice?, expectedInterface?, expectedSpeedKHz?, expectedSerialNumber?, requireSerialNumber?, port?, minReserveForCleanupMs?, goTimeoutMs? }` | **Added in companion fork (`0.8.0-fwdbg.1` / `0.8.0-fwdbg.2`)** (absent in upstream `v0.8.0`). Requires idle server/GDB/RTT/telnet. Pre-warms GDB before touching hardware, starts single-shot server (`maxAttempts=1`, unique SEGGER `-log`), attaches, optionally reads `minimal-core` if soft budget reserve permits, clears breakpoints + runs fast word-wide safe RMW `disarmDebugState()`, resumes via `monitor go`, detaches/quits without `$vKill`/`$k`, stops server, and parses SEGGER `-log` (`JLINK_Halt -> JLINK_Go/GoEx`). Returns `ShortHaltExperimentOutcome` (`experimentSucceeded`, `budgetSatisfied`, `timingGuarantee: "best-effort-soft-budget"`, `haltDurationMs`, `haltToGoCompleteMs`, `demcrState`, `seggerLog`, `finalMcuState: "unknown"`; `isError: true` on failure). | Authorized `Launch` / controlled Halt-recovery experiment ONLY; forbidden in `Probe Test` and `Preserve Attach` |

### 2.3 Target Inspection, Fault, CPU Control, SVD, RTT & Telnet Tools (31 Tools)

| Tool | Parameters | Routing (`useGdb()` true vs false) & Trap Warnings | Intent Rules |
| --- | --- | --- | --- |
| `diagnose_crash` | `{}` | Calls `probe.halt()`, reads regs + `CFSR/HFSR/DFSR/MMFAR/BFAR`, unwinds 32B exception stack if `IPSR != 0` or fault set | Safe in `Preserve Attach` **ONLY after `gdb_connect`** (`useGdb() == true`) |
| `snapshot` | `{ rttLines?: number }` | If GDB not connected, invokes `withPreflight()` + `JLinkExe` (`r; halt` risk on `DHCSR` failure!) | Do NOT call before `gdb_connect` in `Preserve Attach` |
| `device_info` | `{}` | Reads `info registers` via GDB if connected, else `withPreflight()` + `JLinkExe halt; regs` | Only call after `gdb_connect` in `Preserve Attach` |
| `read_registers` | `{}` | Reads CPU core registers via GDB MI when connected | Only call after `gdb_connect` in `Preserve Attach` |
| `read_register` | `{ register: string }` | Reads a single named register | Only call after `gdb_connect` in `Preserve Attach` |
| `read_memory` | `{ address: string, length: number }` | Reads `1..4096` bytes via GDB MI (if connected) or J-Link backend | Only call after `gdb_connect` in `Preserve Attach`; avoid pop-on-read/clear-on-read MMIO |
| `write_memory` | `{ address: string, value: string }` | Writes 32-bit hex word to target memory | **FORBIDDEN** in `Probe Test` and `Preserve Attach`; confirmation required in `Launch` |
| `halt` | `{}` | Interrupts running target in-place via MI `-exec-interrupt` (RSP `0x03`) on the same GDB PID & TCP connection (in `0.8.0-fwdbg.2`; forbids `proc.kill("SIGINT")` on Windows, forbids silent reconnect/`JLinkExe` fallback on failure, requires real `*stopped`; verified on one Windows + ARM Cortex-M4 + J-Link SWD reference bench via `0.8.0-local.2-rc.1`; other MCUs/hosts remain `[Not Hardware Verified]`) | Requires `haltSafetyPolicy` approval; `Preserve Attach` only after `gdb_connect` |
| `resume` | `{}` | Resumes execution (`continue` 500ms timeout / `JLinkExe go`) | **FORBIDDEN** in `Probe Test` and capture stage of `Preserve Attach` |
| `reset` | `{ halt?: boolean, strategy?: number }` | Issues `monitor reset [strategy]`; verifies `PC` in `[VTOR+4 & ~1, +0x20]` when halted unless RTT connected | **FORBIDDEN** in `Probe Test` and `Preserve Attach`; invalidates ALL cached state |
| `step` | `{}` | Executes single assembly instruction (`stepi` / `s`) | `Launch` debug stage only |
| `set_breakpoint` | `{ address: string }` | Sets address breakpoint (`break *0x...` + `info symbol`) | `Launch` only; always mask Thumb bit (`addr & ~1`) |
| `clear_breakpoints` | `{}` | Halts once, clears all GDB breakpoints, and disarms FPB/DWT comparators via safe `DEMCR` RMW in `0.8.0-fwdbg.2` (returns `isError: true` if incomplete). **TRAP on upstream `v0.8.0`**: legacy `clearDebugState()` zeroes `DEMCR = 0`. | Prefer `gdb_command("delete <id>")` for surgical single-breakpoint removal mid-session |
| `list_peripherals` | `{ filter?: string }` | Lists peripherals from loaded `.svd` file (host-side) | Safe in all intents when SVD loaded |
| `read_peripheral` | `{ peripheral: string, registers?: string[] }` | Reads SVD peripheral register group from target (skips write-only, caps at 48 regs) | Only after `gdb_connect` in `Preserve Attach`; pass explicit `registers` to avoid side-effect MMIO |
| `decode_register` | `{ peripheral: string, register: string, value?: string }` | Decodes register fields (host-only when `value` supplied, target-read otherwise) | Supply `value` for zero-touch decoding; live read only after `gdb_connect` |
| `rtt_connect`, `rtt_disconnect`, `rtt_read`, `rtt_search`, `rtt_send`, `rtt_status`, `rtt_clear` | `{}` / `{ count?, oldest? }` / `{ level?, module?, pattern?, count? }` / `{ data }` / `{ address? }` | Passive RTT buffer access / status / optional command send (7 tools) | Read-only capture only unless active command explicitly requested (`Launch`) |
| `telnet_proxy_start`, `telnet_proxy_stop`, `telnet_proxy_status`, `telnet_proxy_read` | `{}` / `{ lines? }` | Telnet TCP relay around RTT stream (4 tools) | Auxiliary inspection only; must be stopped before `gdb_short_halt_experiment` |

### 2.4 Tools Strictly Blocked / Out of Scope in `firmware-debug-gdb` (4 Tools)

- `start_debug_session`: Automatically starts server AND calls `resume()`, breaking `Preserve Attach` halt capture -> **FORBIDDEN in `Preserve Attach` and discouraged in `Launch`** (use explicit `gdb_server_start` -> `gdb_connect`).
- `probe_command`: Always bypasses `useGdb()` and runs `JLinkExe` via `withPreflight()`, evicting active GDB Servers and risking `recover()` reset -> **FORBIDDEN while GDB Server is attached and in `Preserve Attach`**.
- `flash` and `erase`: Out of `firmware-debug-gdb` scope (`erase` performs full-chip erase, ignoring `flash.protectedRanges`) -> **BLOCKED; require explicit authorized flash workflow (`firmware-debug-workflow` / user confirmation) and `flash.allowedRanges` checks**.

## 3. Error Handling & Graceful Degradation Matrix

| Condition | Action | Expected Status |
| --- | --- | --- |
| GNU GDB (`arm-none-eabi-gdb` / `gdb-multiarch`) missing | Do NOT invoke `gdb_connect` or non-GDB fallback for `Preserve Attach`; surface `check_symbols.py` output | `BLOCKED (MISSING_GDB)` |
| ELF lacks `.debug_info` / `.debug_line` | Allow register/disassembly-only inspection ONLY with explicit warning; block source/local-var promises | `LIMITED_NO_DWARF` |
| >1 probes connected under `selection: "auto-if-single"` | Refuse auto-selection; present `list_devices` output to user | `BLOCKED (AMBIGUOUS_PROBE)` |
| GDB port `2331` already listening externally | Refuse to overwrite/kill external process; ask user to close Keil/other server or approve attach | `BLOCKED (PORT_OCCUPIED)` |
| `gdb_disconnect` / `gdb_server_stop` / `gdb_short_halt_experiment` returns `isError: true` | Inspect `errors`, `warnings`, `demcrState`, and `seggerLog`; do NOT auto-retry or reset; verify port/process cleanup | `FAILED / UNKNOWN` |
| `exitPolicy: "reset"` requested | Refused by default (`authorizeReset: true` required) and currently deferred in `0.8.0-fwdbg.2`; target untouched | `REJECTED (DEFERRED)` |
| Any run/wait/reset command times out | Halt automated write/reset progression; mark session state unknown | `UNKNOWN` |
