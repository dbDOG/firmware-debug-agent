# Evidence Routing, Dual-MCP Boundaries, and Probe Handoff

Detailed operational rules for `firmware-debug-workflow`, anchored to source-verified
capabilities of `Serial Agent MCP` (`69d1933` / `1.1.0` cache) and `J-Link MCP`
(`0.8.0-fwdbg.2`, 49 tools, derived from `v0.8.0` / `ad0c023`; local hardware-tested
reference build `0.8.0-local.2-rc.1`).

## 1. Peer Skill Coexistence & Entry Routing

Four independent Skills operate without replacing or merging upstream files:

| Skill | Role | Trigger Boundary |
| --- | --- | --- |
| `firmware-debug-workflow` | Peer entry for comprehensive debugging, evidence routing, patch/Build/Flash/Verify closed loop | Do NOT hijack direct breakpoint/step/variable/backtrace requests or single-channel manual reference queries |
| `firmware-debug-gdb` | Peer entry for source-level GDB (`Probe Test`, `Preserve Attach`, `Launch`, `gdb_short_halt_experiment`) | Referenced by Agent when comprehensive workflow needs volatile SWD/GDB capture, stepping, or short-Halt checks; does not execute full fix/flash loops |
| `serialagent-skill` | Upstream reference guide for Serial Agent UART & Keil tools | Standalone UART inspection or user reference; never overwritten |
| `embedded-debugging` (J-Link upstream) | Upstream reference guide for `jlink-mcp` | Standalone probe capability reference; never merged or renamed upstream |

Note on installed global third-party embedded Skills: if unrelated single-tool Skills overlap
keywords (serial/keil/jlink/gcc/workflow), keep `AGENTS.md` routing explicit and isolate
workspace Skill loading cleanly without touching third-party Skill directories.

## 2. Evidence Lifetime, Four-Tier Grading & Channel Selection

Evaluate three axes before picking tools:
1. **Volatility & Scene Continuity**: Will resetting, flashing, or extra exploratory SWD connects destroy fault registers, SRAM, or stack frames? Verify host-level continuity (USB PnP timestamps, port state, power/LED indicators) before claiming a snapshot matches the original incident.
2. **CPU Runtime State**: Is firmware alive and responsive over UART/RTT, hung in a fault or `DWT->CYCCNT` polling loop, or halted?
3. **Side Effects & Probe Ownership**: Does reading alter outputs, pause real-time actuators, mutate `DEMCR` via SEGGER `InitTarget()`, or contend on the J-Link probe?

Always grade findings explicitly:
- **`CONFIRMED`**: Direct hardware register, memory, SEGGER `-log`, or wire/frame observation.
- **`HIGH_CONFIDENCE`**: Correlated observations matched against verified source/disassembly.
- **`SUSPECTED`**: Unverified hypothesis consistent with partial symptoms.
- **`UNKNOWN`**: Unobserved state, pre-attach raw `DEMCR`, timed-out command, or post-detach physical MCU state without independent verification.

| Channel | MCP / Tooling | Best Used For | Key Limitations & Hazards |
| --- | --- | --- | --- |
| **UART / CDC (Interactive)** | `Serial Agent MCP`: `get_serial_status`, `list_serial_ports`, `connect_serial`, `disconnect_serial`, `read_serial_log`, `clear_serial_log`, `send_serial_data`, `wait_for_output`, `send_and_wait` | Functional failures, AT/protocol traffic, boot banners, single-shot queries when MCU executes normally | Requires VS Code extension + Bridge running (`<USER_HOME>/.serialagent/bridge.json`); `read_serial_log` includes old pre-reset buffer (default `lines=50`, 5000-line/1MB cap); `wait_for_output` returns `{found: false}` cleanly on timeout; Halt pauses UART output (expected side effect, not a second bug). |
| **Bounded Timed Collection** | Local single-process script (`time.monotonic()` deadline, exclusive COM handle or read-only Bridge tap) | Fixed-duration streaming baselines (e.g., 5 s / 30 s), concurrent capture across SWD short-Halt recovery, rate/jitter/CRC verification | **Never rely on multi-turn LLM dialogue timing** to enforce stop deadlines (turn latency easily overruns target windows). Never hold two competing write handles on the same COM port simultaneously; enforce finite sample/time caps and guaranteed close on error. |
| **RTT** | `J-Link MCP`: `rtt_status`, `rtt_read`, `rtt_search`, `rtt_connect`, `rtt_disconnect`, `rtt_send`, `rtt_clear`, `set_rtt_address` | High-rate telemetry or printf logs when firmware actually links SEGGER RTT & probe is idle | **Not zero-cost**: uses J-Link probe (conflicts with external flasher); J-Link Stop Mode polling periodically halts CPU so core cannot stay frozen while collecting RTT; needs `set_rtt_address` (`_SEGGER_RTT`) to survive resets; `rtt_status` memory read needs readable/halted state. |
| **SWD / GDB** | `J-Link MCP` (`0.8.0-fwdbg.2`, 49 tools) via `firmware-debug-gdb`: `gdb_server_start`, `gdb_connect`, `gdb_load`, `gdb_command`, `gdb_wait`, `gdb_backtrace`, `diagnose_crash`, `read_registers`, `read_memory`, `list_peripherals`, `read_peripheral`, `decode_register`, `gdb_short_halt_experiment` | Volatile HardFault/hang state (`Preserve Attach`), breakpoints, stepping, locals, stack unwinding, SVD decoding, atomic short-Halt recovery tests | Requires GNU GDB (`arm-none-eabi-gdb`/`gdb-multiarch`) for safe zero-reset `Preserve Attach`; non-GDB `withPreflight()` tools when `useGdb()==false` risk `recover()` **`r; halt` reset**; non-Reset Attach still executes SEGGER `InitTarget()` (can alter `DEMCR`); never use `start_debug_session` in `Preserve Attach`; check `debug.haltSafetyPolicy` before halting actuators/power stages. |
| **Waveforms / Scope** | None (`[MCP Unsupported]`) | Physical signal timing, SPI clock phase, I2C ACK/glitches, baud drift, analog power rails | Neither MCP captures logic analyzer or oscilloscope data. Report missing capability explicitly and guide user's manual measurement. |

### 2.1 Serial Port Resource Ownership & Release Protocol

When diagnosing UART/serial issues via `Serial Agent MCP`:
1. **Check & Record Ownership First**: Call `get_serial_status` before calling `connect_serial`.
   - If `connected == true`, classify the connection as **`user-owned`** — do NOT disconnect it unless the user explicitly asks.
   - If `connected == false` and the Agent opens the port via `connect_serial`, classify it as **`agent-temporary`**.
2. **Mandatory Release of Temporary Connections**: Before ending the task — including on `wait_for_output` timeout, 0-byte silence, CRC errors, exceptions, or cancellation — call `disconnect_serial`, then call `get_serial_status` to confirm `connected == false` and `isReconnecting == false`.
   - If `disconnect_serial` fails or status remains connected/unknown, report the cleanup failure explicitly; NEVER claim the port was released.
   - Do NOT rely on auto-reconnect.
3. **Continuous Monitoring Exception**: Only when the user explicitly asks to keep listening, preserve the connection, clearly report the open port/baud, and tell the user how to disconnect later (`disconnect_serial`).
4. **No Unsolicited SWD Escalation**: On pure UART silence, check serial connection/ports/logs/baud/config first and confirm physical power/wiring with the user before escalating to `J-Link MCP` / SWD.
5. **Enforcement Level Disclosure**: `Serial Agent MCP` does not enforce an OS-level automatic disconnect hook on session end; MCP port cleanup is governed at the **Skill instruction level** (whereas local bounded Python scripts enforce `try/finally: close()` at execution level).

## 3. Dual-MCP Boundary & Verified Tool Constraints

### 3.1 `Serial Agent MCP` Constraints (`69d1933` / `1.1.0` cache)

- **14 vs 13 tools**: Upstream repo `HEAD` registers 14 tools (`run_custom_command` added);
  npm-cached `1.1.0` exposes 13 tools without `run_custom_command`. Verify tool presence in active host before relying on `run_custom_command`.
- **5-second HTTP request timeout trap**:
  - `wait_for_output` (`timeout`, 1..120s def 30s) and `send_and_wait` (`timeout`, 1..120s def 10s) extend HTTP timeout to `(timeout + 5) * 1000` ms.
  - `build_keil_project {}`, `flash_keil_firmware { artifactPath? }`, `build_and_flash_keil {}`, and `run_custom_command {}` ALL inherit default `timeoutMs = 5000`.
  - When a Keil build or flash exceeds 5s, the MCP call errors with a client timeout while the VS Code extension keeps running the child process under `keilTaskRunning`; immediate retries receive HTTP `409 KEIL_TASK_BUSY`.
- **Target ambiguity in `build_keil_project`**: Accepts empty `{}` parameters only and uses extension config `serialagent.keil.target` (defaulting to first target if unset). Always check `check_keil_config` output against `project.json` `build.targetName` before building. When explicit target selection, >5s timeouts, or no VS Code Bridge is needed, prefer `scripts/keil_build.py` and never mix unverified artifacts from both builders in the same task.
- **J-Link multi-probe blindness in `flash_keil_firmware`**: Extension builds `-CommandFile` with `r; halt; loadfile ...; r; go; exit` and passes `-AutoConnect 1` without `-SelectEmuBySN`. When >1 J-Link probe is connected, `Serial Agent` flash cannot select by serial number.
- **No flash range protection**: All configured `Serial Agent` flasher backends (`serialagent.flash.method`) perform no `allowedRanges`/`protectedRanges` bounds verification.

### 3.2 `J-Link MCP` (`0.8.0-fwdbg.2`, 49 Tools) Relevant Handoff & Safety Details

- **Single probe ownership & Multi-MCP Coexistence**: `gdb_server_status` exposes internal state + `lastStartDiagnostics` + recent output for its own child server process only, NOT external IDEs (Keil debugger), other CLI terminals, or `Serial Agent` `JLink.exe` runs. Multiple MCP processes may coexist safely (e.g., remote debugging in another terminal); do NOT equate process presence with local probe occupation, and never preempt another active session. Always run `scripts/check_station.py` for local TCP port checks (`2331`, `19021`, `2332`) before starting or handing off probe ownership.
- **Single-shot startup & SEGGER logs**: Pass `gdb_server_start { maxAttempts: 1, seggerLog: true, logDir }` for strict single-shot bringup and non-overwriting audit trails.
- **Safe `exitPolicy` & `DEMCR` RMW cleanup (`0.8.0-fwdbg.2` vs `v0.8.0`)**:
  - `gdb_disconnect` and `gdb_server_stop` support `{ exitPolicy?: "leave-halted" | "leave-running" | "reset", authorizeReset?, resetHalt? }` with `DisconnectHandoff`.
  - Safe RMW `disarmDebugState()` clears ONLY `DEMCR.VC_CORERESET` (bit 0) and preserves `DEMCR.TRCENA`, `MON_*`, `DWT_CTRL.CYCCNTENA`, and `DWT_CYCCNT` (unlike unpatched upstream `v0.8.0` `clearDebugState()`, which wrote `DEMCR = 0`).
  - `exitPolicy: "reset"` is forbidden by default and currently **deferred** even when `authorizeReset: true`.
  - Post-exit `finalMcuState` is reported honestly as `"unknown"` until independently verified.
- **Atomic Short-Halt (`gdb_short_halt_experiment`)**: Runs pre-warm -> single-shot server -> attach -> optional `minimal-core` -> mandatory safe disarm -> `monitor go` -> `$D` detach -> server stop -> SEGGER `-log` `haltDurationMs` measurement inside one call; requires idle server/GDB/RTT/telnet.
- **Flash/Erase hazards**:
  - `flash { filePath, baseAddress? }`: stops GDB/RTT/GDB Server, runs `JLinkExe` `r; halt; loadfile ...; r; go`, then restarts GDB Server/RTT; lacks `allowedRanges`/`protectedRanges` guard.
  - `erase {}`: performs **full-chip erase** without address parameters; strictly incompatible with preserving Bootloader/calibration sectors in `flash.protectedRanges`.

## 4. `UNKNOWN` State Recovery & Single-Owner Probe Handoff

### 4.1 Serial Agent 5-Second Timeout Recovery (`build` / `flash` / `build_and_flash`)

1. Do NOT classify timeout as clean failure and do NOT re-run flash or switch to `J-Link MCP` `flash`.
2. Mark `session-record.json` `operations.status = "unknown"` and `final.mcuState = "unknown"`.
3. Wait conservatively and inspect non-destructive signals:
   - Did UART emit new boot banner / firmware version via `wait_for_output(pattern=..., scanBuffer=true)` or `read_serial_log`?
   - For builds: did expected `symbolFile` / `.hex` / `.bin` on disk update SHA256 (`scripts/check_symbols.py`)?
   - Poll readiness passively once lock clears (`check_keil_config` + user confirmation) rather than blind retry.

### 4.2 Probe Handoff Protocol (GDB Session <-> Flasher)

1. Verify `project.json` defines exactly ONE `flash.owner` (`serial-agent-keil` OR `jlink-mcp`). Never swap automatically on error.
2. **Pre-Flash Offline Gate (Non-Bypassable in Workflow)**:
   - Record build provenance with `scripts/session_record.py record-build` (`sameBuildVerified` + disk `SHA256`).
   - Run `scripts/check_flash_image.py --image <flashArtifact> --project <project.json> --json` and bind it with
     `scripts/session_record.py record-image-check` so `imageSha256` matches `build.flashArtifactSha256`.
   - Run `scripts/session_record.py preflight-flash --session <id> --flash-owner <owner> --json` and obtain explicit user authorization,
     then mark `scripts/session_record.py begin-op --op-type flash --owner <owner>` before calling MCP.
3. **GDB -> Serial Agent Flash**:
   - Complete `firmware-debug-gdb` 5-step `TEARDOWN` (`delete` session breakpoints -> `gdb_disconnect(exitPolicy=...)` -> `gdb_server_stop(exitPolicy=...)`).
   - Confirm `gdb_server_status` shows stopped AND `scripts/check_station.py` shows ports `2331`/`19021`/`2332` free.
   - Verify `scripts/validate_configs.py`, `scripts/check_flash_image.py`, and `scripts/session_record.py preflight-flash` passed + user authorization before calling `flash_keil_firmware`.
4. **Serial Agent Flash -> Post-Flash Verification / GDB**:
   - Confirm Serial Agent build/flash finished cleanly (not stuck in `KEIL_TASK_BUSY` / `UNKNOWN`); if interrupted or timed out,
     keep `session-record.json` locked until `resolve-recovery --confirm-process-stopped true --evidence "..."`.
   - Compute `SHA256` for both `symbolFile` (`check_symbols.py`) and flashed artifact; record completion via `session_record.py finish-op`.
   - If UART verification suffices, stay on `Serial Agent MCP`; only re-attach J-Link after confirming J-Link flash process exited and loading matching new symbols via `gdb_load(elfFile=..., flash=false)`.
