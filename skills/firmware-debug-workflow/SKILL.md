---
name: firmware-debug-workflow
description: >-
  Comprehensive closed-loop embedded firmware debugging workflow across generic
  MCUs, probes, and RTOS/bare-metal projects: Keil (.uvprojx/.uvproj) project
  and target discovery, controlled Keil builds, Flash/Erase image load-address
  and protected-range safety checks, locked session preflight, fault
  classification, lifetime- and side-effect-driven evidence routing (UART log
  triage via Serial Agent MCP with strict port ownership/cleanup, optional RTT
  or SWD/GDB via J-Link MCP), multi-layer diagnosis, minimal safe patching,
  single-owner Build/Flash/Verify regression, and strict validation reporting.
  Peer to firmware-debug-gdb; do not intercept explicit user requests for source
  breakpoints, stepping, variable inspection, call stacks, direct hardware
  attach, or ending an active GDB session (leave-running / leave-halted), do not
  activate for plain non-embedded C/software questions, and do not shadow
  standalone serialagent-skill or J-Link embedded-debugging tool manuals.
---

# Firmware Debug Workflow

Adapted from upstream `notnameuse/embedded-debug-skill` (`001a30c`, MIT) into a
cross-MCU, cross-probe, configuration-driven comprehensive troubleshooting
workflow operating over two independent MCPs (`Serial Agent MCP` and
`J-Link MCP` `0.8.0-fwdbg.2`, 49 tools; compatible baseline upstream `v0.8.0`).

## 1. Peer Architecture, Skill Routing, and Safety Boundaries

1. **Peer Entry Model (No Forced Chain)**:
   - `firmware-debug-workflow` (this Skill) and `firmware-debug-gdb` are **peers**
     under the Agent. Neither Skill programmatically invokes the other; the Agent
     reads guidance and calls MCP tools directly. Both self-developed Skills target
     Antigravity CLI (`agy`) workflows and stay separate from shared multi-CLI Skill directories.
   - `serialagent-skill` (Serial Agent upstream) and `embedded-debugging` (J-Link
     upstream) remain independent reference Skills without modification or merging.
   - **When to use this Skill**: End-to-end fault investigation, root-cause
     localization, code patching, build/flash/verify regression, multi-layer
     bus/RTOS/DMA/peripheral issues, or unknown board failures.
   - **When NOT to intercept**:
     - Plain desktop C/C++ code explanations or general programming questions (**L0**): do NOT activate embedded workflows or run hardware/project preflight scripts.
     - Explicit source-level GDB tasks (set breakpoints, step/next, inspect local
       variables, examine crash registers/backtrace, Probe Test / Preserve Attach /
       Launch, ending an active GDB session with `leave-running`/`leave-halted`, or
       atomic short-Halt experiments) route directly to `firmware-debug-gdb`.
     - Pure open-loop serial log/AT inspection belongs to read-only `Serial Agent MCP`
       usage (`serialagent-skill`), without invoking J-Link or flash tools.
     - Explicit J-Link tool reference queries can use upstream `embedded-debugging`.
     - Do not assume Skill routing removes conflicts with globally installed third-party
       embedded Skills; keep project/workspace trigger discipline explicit.
   - **Full-Chip Erase & Flash Protection**: Any request to flash or erase memory
     (including "erase the whole chip / ignore old configs") MUST verify `flash.allowedRanges`,
     `flash.protectedRanges` (Bootloader / NV calibration), `flash.owner`, and explicit
     multi-item user confirmation; refuse direct `erase` immediately when protected
     regions would be destroyed.

### 1.1 On-Demand Task Tiering (`L0`–`L3`) — Avoid Over-Preflight Without Weakening Safety

Scale tool calls and response verbosity to the actual risk tier (**never bypass L3 safety gates to save tool calls**):

| Tier | User Intent Examples | Allowed / Expected Scope | Forbidden / Avoid |
| --- | --- | --- | --- |
| **`L0`** | Plain C/C++ explanation, generic algorithms, non-hardware Q&A | Read only the target source file and answer concisely | Do NOT load embedded preflight scripts or call MCP tools |
| **`L1`** | Offline project discovery, "how to build", compile-error diagnosis, offline static code review | Read only necessary files (`README.md`, build logs, `.c`/`.h`, `.uvprojx`, target JSON); run at most lightweight read-only discovery (`discover_project.py` / `validate_configs.py` when needed); reply concisely without a 12-section debug report | Do NOT run full station/symbol/flash-image chains or invoke `J-Link MCP`; do NOT edit/build/flash without authorization |
| **`L2`** | Read-only environment check (`Probe Test`), UART/serial log triage | Stay strictly on the relevant channel first (UART issues inspect `Serial Agent MCP` first; do NOT expand to `J-Link MCP`/SWD unless UART proves insufficient or user asks). Reuse still-valid offline check outputs in the same unchanged context | NEVER reuse stale authorizations, board identities, or live port/probe occupancy; NEVER halt/reset/flash; release any temporary Agent-opened serial connection |
| **`L3`** | `Halt`, `Attach`, breakpoints, stepping, `Reset`, `Flash`, `Erase`, `write_memory` | Enforce FULL preflight gates (`validate_configs`, `check_station`, `check_symbols`/`check_flash_image`, `session_record`), explicit user authorization, and full validation reporting | NEVER skip safety gates to reduce tool calls |

### 1.2 Multi-MCP Instance Coexistence & Local Hardware Resource Exclusivity

- Multiple CLI/MCP instances may legitimately coexist (e.g., separate terminals or one session assisting a remote machine while another accesses a local bench).
- **Do NOT equate the existence of another MCP `node` process with hardware contention.** Evaluate local vs remote hardware resources independently.
- One physical debug probe, COM port, or GDB TCP port (`2331`/`19021`/`2332`) MUST NOT be controlled concurrently by multiple sessions.
- Never kill or preempt another session's processes; if actual resource contention is observed (busy port, probe occupied, COM open failure), stop safely and report it.
- **Limitation Disclosure**: Current MCPs and helper scripts do not provide cross-process atomic hardware locks across independent processes/hosts; exclusivity relies on preflight port/status checks plus operator discipline.
2. **No New Relay MCP & No MCP Cross-Misuse**:
   - Agent calls `Serial Agent MCP` (UART, Keil build, configured flash) and
     `J-Link MCP` (SWD, GDB MI, fault/SVD/RTT, short-Halt experiment, flash) directly.
     MCPs never call each other.
   - Never use `J-Link MCP` for UART frame I/O, and never use `Serial Agent MCP`
     to inspect CPU registers, call stacks, or CMSIS Fault bits.
3. **Workspace Confinement & Disclosed Enforcement Boundaries**:
   - Skill text improves Agent consistency; it cannot physically block direct MCP tool calls
     when running in auto-approve / `allowNonWorkspaceAccess` host modes. Both `Serial Agent MCP`
     (including its VS Code Bridge fallback picking first discovered `.uvprojx` and `flashWithJLink`
     accepting arbitrary paths) and `J-Link MCP` (`flash`, `erase`, `write_memory`, `gdb_load`)
     lack MCP-level workspace jails or sector locks. OS-level workspace sandboxing (`--sandbox`)
     plus explicit user confirmation remain required for hardware safety.
   - Within workflow scripts, enforce strict **workspace-relative / canonical non-reparse path confinement**:
     firmware repository artifacts stay within `workspaceRoot`; debugging runtime files stay within
     `FIRMWARE_DEBUG_HOME` (`resolve_session_path` / `resolve_station_path` reject `..` traversal and
     separators); `.agents/firmware-debug-env.json` lookup stops at workspace root or `.git`;
     UNC paths, NTFS junction/symlink escapes, and writes/hardlinks into the read-only debugging tool
     repository are rejected (`check_confined_path`).
   - High-risk operations (`halt`, `reset`, `flash`, `erase`, `write_memory`, user-program execution,
     bootloader updates) MUST obey bound profile rules, preflight scripts, and explicit user authorization.

## 2. Project, Station, Session Configs & Scripts

Load configuration before taking target actions (never hardcode MCU names, COM ports,
probe serial numbers, SRAM addresses, protocol frames, battery capacity, or board wiring):

1. **`FIRMWARE_DEBUG_HOME` resolution priority**:
   - Explicit `--data-home` parameter > environment variable `FIRMWARE_DEBUG_HOME` >
     workspace-local `.agents/firmware-debug-env.json` (`firmwareDebugHome` & optional
     `defaultStation`) > default `<USER_HOME>/.firmware-debug`.
   - Third-party tools (Antigravity CLI, npm, Serial Agent Bridge) manage their own caches
     and do NOT read `FIRMWARE_DEBUG_HOME`.
   - **Self-contained scripts & Antigravity-exclusive distribution**: When running from the source
     repository, invoke `scripts/<script>.py`; when packaged via `scripts/package_skills.py build-package`,
     each Skill bundles its required `<skill-dir>/scripts/<script>.py` and `config/*.example.json`
     as plain ordinary files for Antigravity-only deployment (`<USER_HOME>/.gemini/config/` or
     project `.agents/skills.json`), keeping shared multi-CLI directories untouched.
2. **Configuration, Multi-Target Profiles & Evidence Separation**:
   - **Project profiles** (`debug/targets/<profile>.json` when isolated board/role variants exist, or legacy `debug/project.json`; template `config/project.example.json`):
     `target.{device, architecture, hardwareRevision, svdPath}`,
     `build.{system, projectFile, targetName, imageRole, symbolFile, flashArtifact, expectedSymbolSha256, expectedFlashArtifactSha256, sourceFreshnessStatus, artifactChecks}`,
     `flash.{owner, defaultFlashAllowed, allowedRanges, protectedRanges, requireVerify}`,
     `binding.{workspaceRoot, projectConfigPath, keilProjectFile, targetName, device, hardwareRevision, imageRole, boardConfirmationRequired}`,
     `evidence.{channels, prefer}`, `debug.{defaultIntent, allowAutoReset, haltSafetyPolicy, exitPolicy}`.
   - **No Silent Multi-Profile Fallback**: Whenever `debug/targets/*.json` exists, ALL workflow helpers reject
     omitting `--project` / `--project-config` with `AMBIGUOUS_TARGET_PROFILE` instead of falling back to `debug/project.json`.
   - **Station config** (`<FIRMWARE_DEBUG_HOME>/stations/<station>.json`, template `config/station.example.json`):
     `probe.{provider, interface, speedKHz, selection, serialNumber}`, `uart.{port, baudRate, usbIdentity}`,
     `tools.{keilPath, jlinkInstallDir, gdbPath}`, `preflight.{requireOfficialProbe, requireSerialNumber}`.
   - **Session record** (`<FIRMWARE_DEBUG_HOME>/sessions/<run-id>.json`, template `config/session-record.example.json`):
     strong `targetBinding`, board identity, single-build SHA256 linkage (`symbolSha256` & `flashArtifactSha256`),
     `flashOwner`, `probeOwner`, `status`, `final.mcuState`, `final.probeReleased`, `final.regression`.
3. **Required Offline Preflight, Image Safety & Session Helpers (Invoke On-Demand per §1.1)**:
   - **Unified CLI Flag Contract**: All JSON-config scripts (`validate_configs.py`, `check_station.py`,
     `check_symbols.py`, `check_flash_image.py`, `session_record.py`) accept BOTH `--project` and
     `--project-config` interchangeably for target debug config JSON (conflicting values are rejected
     with `PROJECT_ARG_CONFLICT`). By contrast, `discover_project.py` and `keil_build.py` keep
     `--project` strictly for Keil `.uvprojx`/`.uvproj` build files and `--project-config` strictly
     for target debug config JSON (passing `.json` to `--project` is rejected with `INVALID_KEIL_PROJECT_ARG`).
   - `scripts/discover_project.py` — read-only Keil `.uvprojx`/`.uvproj` & `userPrograms` scanner (`--workspace`, optional `--project <.uvprojx>`, optional `--project-config <profile.json>`)
   - `scripts/validate_configs.py` — Schema, binding & Flash range validation (`--project`/`--project-config`, `--station`, `--session`)
   - `scripts/check_station.py` — read-only tool paths, profile ambiguity & port conflict check (`--station`, `--project`/`--project-config`, `--intent`)
   - `scripts/check_symbols.py` — ELF/AXF DWARF, SHA-256 & 3-layer Symbol Trust gate (`--elf`, `--symbol`, `--project`/`--project-config`, `--board-parity-level`)
   - `scripts/init_environment.py` — idempotent `FIRMWARE_DEBUG_HOME` & draft station check/init
   - `scripts/check_dependencies.py` — offline-first Standard/Full dependency, MCP contract, Bridge & Skill conflict check (`config/dependencies.json`)
   - `scripts/keil_build.py` — explicit-target local Keil build (blocks `userPrograms` unless `--allow-user-prog`; `--project <.uvprojx>`, `--project-config <profile.json>`)
   - `scripts/check_flash_image.py` — 4-layer offline image ownership, variant marker, SHA-256, load-range & Bootloader lock check (`--image`, `--project`/`--project-config`)
   - `scripts/session_record.py` — locked session record, `preflight-flash`, `preflight-gdb`, `UNKNOWN` recovery (`--project`/`--project-config`)
   - Progressive probe policy: do NOT reject non-official probes or missing serial numbers when
     `preflight.requireOfficialProbe=false` and `requireSerialNumber=false`, provided only one probe matches.

## 3. Standard State Machine and Five-Layer Diagnosis

Execute comprehensive debugging using the deterministic state loop:

```text
INIT -> REPRODUCE -> COLLECT -> HYPOTHESIS -> LOCALIZE -> PATCH -> BUILD -> FLASH -> VERIFY -> DONE / ITERATE
```

- **`INIT`**: Confirm MCU/architecture, build system & Target, image role (Boot/App/Test),
  RTOS vs bare-metal, probe/UART station binding, safety policy, and baseline build hash.
- **`REPRODUCE`**: Capture deterministic triggers (inputs, packet sequences, high load,
  uptime, voltage/temperature, reset count). If intermittent, log frequency and triggers first.
- **`COLLECT`**: Route channels by **evidence lifetime, runtime state, and side effects** (§4),
  preserving fault-scene continuity and grading every finding (`CONFIRMED` / `HIGH_CONFIDENCE` / `SUSPECTED` / `UNKNOWN`).
- **`HYPOTHESIS`**: Form 3–5 concrete hypotheses with explicit falsification checks.
- **`LOCALIZE`**: Narrow along the **Five-Layer Stack** (`Physical -> Driver -> RTOS/Scheduler -> Application -> Protocol`).
  Detailed domain playbooks (incl. Cortex-M `DWT->CYCCNT` / `DEMCR` resource conflicts) live in `references/domain-diagnostics.md`.
- **`PATCH -> BUILD -> FLASH -> VERIFY`**: Apply minimal fixes under §6 rules, execute single-owner
  build/flash/verify (§7), and repeat with retained evidence if unverified or failing.

## 4. Evidence Lifetime Routing, Bounded Collection & Peer GDB Handoff

Choose channels dynamically — **never mechanically enforce "UART first"** (`references/evidence-routing.md`):

| Evidence Situation | Preferred Channel & Order | Critical Safeguards |
| --- | --- | --- |
| Live protocol/boot/functional bug; CPU running normally | **UART** (`Serial Agent MCP`: `get_serial_status` -> `read_serial_log` / `wait_for_output` / `send_and_wait`) | Check `get_serial_status` first and record ownership (`user-owned` vs `agent-temporary`). Never close a user's existing connection silently; **always `disconnect_serial` any temporary connection opened by the Agent** (including on timeout, empty output, CRC error, or cancellation) unless the user explicitly requested continuous monitoring. Distinguish old buffered logs (`read_serial_log`) from current run; call `clear_serial_log` ONLY *after* saving prior evidence. Zero J-Link calls unless UART proves insufficient or user asks. |
| Timed streaming window, baseline rate check, or concurrent SWD-recovery observation | **Local single-process bounded collector** (`monotonic` clock, exclusive port ownership) | **Never rely on multi-turn LLM scheduling** to enforce 5 s / 30 s stop windows! Use a local single-process script with OS monotonic deadline, frame CRC validation, and guaranteed `try/finally` close; never open the same COM port from both Serial Agent and a local script concurrently. |
| Firmware integrates RTT & probe is idle | **RTT** (`J-Link MCP`: `rtt_status` -> `rtt_read` / `rtt_search`) | RTT uses probe hardware and J-Link stop-mode polling pauses CPU briefly; confirm probe owner is idle and configure `set_rtt_address` across resets. |
| HardFault / crash / watchdog reset imminent / hang | **Preserve volatile CPU context first** (`firmware-debug-gdb` **`Preserve Attach`** rules) | Verify fault-scene continuity first (host PnP/port/power observations) and avoid extra `JLink.exe` connects. Do NOT reset, flash, `build_and_flash_keil`, or `start_debug_session` before capture! Remember non-Reset Attach still runs SEGGER `InitTarget()` and can mutate `DEMCR`. Require GNU GDB + `gdb_server_start(maxAttempts=1, seggerLog=true)` -> `gdb_connect` (`useGdb()==true`) BEFORE non-GDB `withPreflight` reads. |
| Controlled short-Halt communication resilience test | **`gdb_short_halt_experiment`** (`J-Link MCP 0.8.0-fwdbg.2`, via `firmware-debug-gdb` rules) | Single atomic call (pre-warms GDB before Halt, single-shot server, safe `DEMCR` RMW disarm, `monitor go`, `$D` detach, SEGGER `-log` Halt duration). Pair with an independent local monotonic-clock serial collector to verify post-detach recovery (`finalMcuState` from MCP is always `"unknown"`). |
| Need breakpoints, stepping, locals, DWT watchpoint | Delegate workflow rules to **`firmware-debug-gdb`** | Reuse `firmware-debug-gdb`'s 3 intents, `PRECHECK -> TEARDOWN` lifecycle, async `gdb_wait` `*stopped` rule, `exitPolicy` (`leave-halted`/`leave-running`/`reset` deferred), and safe `DEMCR` RMW rules. |
| Waveform / analog timing (I2C ACK, SPI CS, UART baud error, PWM) | External logic analyzer / oscilloscope (`[MCP Unsupported]`) | **Both MCPs lack oscilloscope/logic-analyzer capture.** Never fabricate waveform data; degrade explicitly and tell the user the minimal probe points and trigger to measure. |

**Controlled Escalation & Fallback**:
- Escalate from UART/RTT to SWD/GDB only when (a) logs are absent/insufficient,
  (b) CPU registers, fault regs, memory, stack, or breakpoints are needed,
  (c) volatile crash state must be preserved immediately, or (d) user asks.
- **Actuator/Power Safety**: For motors, heaters, power electronics, or safety-critical
  outputs (`debug.haltSafetyPolicy`), confirm safe state before any Halt/Reset.
- **No False Failure From Halt**: UART silence *during* GDB Halt is expected, not a second crash;
  conversely, post-detach silence with a frozen main-loop indicator points to CPU/scheduler/DWT/peripheral lockup, not merely a host serial quirk.

## 5. Domain Methodologies Summary

Full step-by-step inspection procedures and the 12-case decision table are preserved in
`references/domain-diagnostics.md` (common Cortex-M and RTOS/FreeRTOS patterns labeled
explicitly as examples, never tied to a single vendor):
- **RTOS / Scheduling**: Task states, Stack High Water Mark, Heap floor & fragmentation,
  Queue/Mutex ownership, `FromISR` API + NVIC priority bounds, deadlock vs priority inversion.
- **Fault Context (`HardFault` / `BusFault` / `UsageFault` / `MemManage`)**: Preserve
  `PC`/`LR`/`SP`/`xPSR`/`R0-R3`/`R12` + `CFSR`/`HFSR`/`MMFAR`/`BFAR`; separate `PRECISERR`,
  `IMPRECISERR`, `INVSTATE`, `UNALIGNED`, `DIVBYZERO`, invalid stacked PC; decode offline or via `firmware-debug-gdb`.
- **Memory Corruption**: Address check, neighbor inspection, DMA bounds, `memcpy` lengths,
  ISR/Task races, lifetime bugs, bounded DWT watchpoint checks via `firmware-debug-gdb`.
- **DMA & D-Cache Coherency**: Stream/channel, peripheral/memory addresses, width, `NDTR`,
  buffer lifetime, `Clean`/`Invalidate` + MPU non-cacheable regions on cached Cortex-M cores.
- **Serial Buses (UART/DMA, I2C, SPI, CAN/USB)**, **Real-Time Measurement** (`GPIO`, `DWT->CYCCNT`
  scaled by CPU frequency + debugger `DEMCR.TRCENA` conflict check), & **Structured Logging** (observer-effect disclosure).

## 6. Safe Code Modification Rules

**Strictly Prohibited**:
1. Large-scale refactoring without recorded live evidence explaining root cause.
2. Swallowing Faults, watchdog triggers, or error codes just to stop crashes.
3. Blindly boosting all task priorities, inflating all task stacks, disabling caches,
   or masking interrupts without proving the mechanism.
4. Adding retry loops to mask physical/timing/race bugs or editing production configs silently.

**Required Fix Cycle**: `Record phenomenon -> Form falsifiable hypothesis -> Minimal verification -> Prove cause -> Minimal patch -> Build -> Flash -> Original-condition regression`.

## 7. Build -> Flash -> Verify Closed Loop (Ownership, Consistency, Timeout `UNKNOWN`)

Every fix cycle MUST enforce single-ownership and provenance traceability in `session-record.json`.
Compilation, hardware flashing, online debugging, and serial communication are **four decoupled modules**:
`Keil MDK (µVision / UV4.exe)` (`UV4.exe` is the Keil MDK 5 CLI binary, not legacy Keil 4) is strictly optional and
required **only** when building or flashing Keil `.uvprojx`/`.uvproj` projects. When the user already has valid
ELF/AXF and BIN/HEX artifacts from another IDE/toolchain, register them with `session_record.py record-prebuilt`
(performs real loadable-byte consistency checking, keeps `artifactOrigin="external-prebuilt"`, never marks flashed
or `TRUSTED`, and requires explicit `--user-authorized` in `preflight-flash`) and use `flash.owner="jlink-mcp"`
without Keil. Built-in automated build engines for CMake/GCC/EIDE are **not** included.

1. **Build Selection, Multi-Target Guard & Keil User-Program Control**:
   - Run `scripts/discover_project.py` first; whenever `debug/targets/*.json` exists, explicitly bind
     `--project-config <profile.json>` (`AMBIGUOUS_TARGET_PROFILE` blocks implicit `debug/project.json`
     fallback) and bind `session_record.py create --project <profile.json> --workspace <repo>`.
   - Inspect `userPrograms` (`BeforeCompile` / `BeforeMake` / `AfterMake`) before building; `scripts/keil_build.py`
     blocks enabled Keil user programs (`KEIL_USER_PROG_BLOCKED`) unless explicitly audited and authorized with `--allow-user-prog`.
   - For Keil projects (`build.system == "keil"`), choose ONE deliberate build engine per task:
     - **Option A (`Serial Agent MCP`)**: Use `check_keil_config` FIRST, then `build_keil_project({})` ONLY when
       the VS Code Bridge is active, no conflicting user programs or ambiguous profiles exist, active Target strictly
       matches bound `build.targetName`, and builds reliably finish within the 5-second HTTP timeout.
     - **Option B (`scripts/keil_build.py`)**: Prefer this helper whenever explicit `--project-config` / `--target` binding,
       user-program gating, builds exceeding 5 seconds (`--timeout`), independent error/warning/footprint logs, SHA256 provenance,
       `--dry-run` preview, or headless CLI execution is required.
     - **No Silent Mid-Task Engine Mixing**: Record `buildEngine` in `session-record.json` and never mix unverified artifacts.
   - For non-Keil projects (CMake/GCC/Makefile/EIDE/external): use external build tools (not built-in) and register existing ELF/AXF + BIN/HEX via `scripts/session_record.py record-prebuilt` (`check_flash_image.py` skips Keil XML binding while keeping all address/range/SHA-256/Bootloader checks active).
2. **Same-Build Artifact Provenance, 3-Layer Symbol Trust & Build != Verified**:
   - Record build commit/time, `symbolFile` `SHA256`, and `flashArtifact` `SHA256` together via `session_record.py record-build`.
   - Separate three symbol trust layers strictly (`check_symbols.py` & `session_record.py preflight-gdb`):
     1) **ELF/DWARF structural validity** (`elfDwarfValid`),
     2) **Build provenance vs current source** (`matchesCurrentSourceBuild`),
     3) **Live board Flash parity** (`matchesBoardRunningFirmware`).
     When any required layer fails, `symbolTrustState = "UNTRUSTED"` (allow raw hardware-only GDB only via `--raw-hardware-only`).
   - Do **NOT** trust `UV4.exe` exit code, file timestamps, or sizes alone.
   - **Strict Boundary**: A successful build NEVER performs or implies Flash (`build != flashed != board-verified`).
3. **Single Flash Owner, Multi-Variant Image Binding & Bootloader Protection**:
   - Exactly ONE Flash Owner per task (bound profile `flash.owner`: `serial-agent-keil` OR `jlink-mcp`).
   - Run BOTH `scripts/validate_configs.py` AND `scripts/check_flash_image.py` before programming:
     4-layer verification (workspace/XML ownership, ELF variant markers, `SHA256` parity, real ELF/HEX/BIN load addresses vs `allowedRanges`/`protectedRanges`),
     plus **Bootloader Default No-Flash Policy** (`BOOTLOADER_FLASH_DISABLED_BY_DEFAULT` unless explicit `--allow-bootloader-flash`).
   - Gate flash actions with `scripts/session_record.py preflight-flash` + explicit user authorization.
   - **Disclosed Non-Bypass Boundary & MCP Gap**: Neither `Serial Agent MCP` nor `J-Link MCP` enforces sector locks internally
     (`J-Link` `erase` is full-chip erase; `flashWithJLink` lacks `-SelectEmuBySN` for multi-probe selection).
4. **Probe Handoff Barrier**:
   - Finish `firmware-debug-gdb` teardown (`gdb_disconnect` -> `gdb_server_stop` for owned server) and confirm
     `gdb_server_status` + `scripts/check_station.py` ports free BEFORE calling `flash_keil_firmware` / `build_and_flash_keil`.
   - After flashing, re-acquire probe ownership cleanly and reload matching new symbols (`gdb_load(..., flash=false)`).
5. **Build / Flash Timeout -> `UNKNOWN` State Protocol**:
   - **Verified Constraint (`Serial Agent MCP`)**: Default **5000 ms** HTTP timeout for `build_keil_project`,
     `flash_keil_firmware`, `build_and_flash_keil`, and `run_custom_command`; concurrent retries fail with HTTP `409 KEIL_TASK_BUSY`.
   - **Helper Timeout (`scripts/keil_build.py`)**: Timeout, live child, exit `20`, or missing build summary returns **`UNKNOWN`** (`exit=3`).
   - Whenever either path enters **`UNKNOWN`** or has an interrupted `pendingOperation`:
     1) Immediately mark `operations.status` / `final.mcuState` as **`UNKNOWN`** (timeout != confirmed failure).
     2) **FORBID** switching to another build/flash backend blindly or blind immediate retries.
     3) Observe passive evidence cleanly (wait for `KEIL_TASK_BUSY` / UV4 exit, verify disk `SHA256`, check UART boot banner)
        and clear only via `session_record.py resolve-recovery --confirm-process-stopped true --evidence "..."`.

## 8. Acceptance Criteria, Report Format, and Worked Examples

A fix is **"Verified Complete"** ONLY when ALL 6 hold:
1. Original failure condition re-tested and no longer reproduces (or root cause directly proven + targeted patch applied);
2. Build succeeded cleanly for intended `targetName`;
3. Firmware flashed via single authorized Flash Owner & matching artifact verified on board;
4. Post-flash UART/RTT/SWD runtime identity confirmed matching new build;
5. Critical regressions passed under original workload conditions;
6. No new Fault, deadlock, resource leak, or timing regression introduced.

**Mandatory Honest Unverified Statement**: Whenever build succeeds or code is edited
WITHOUT on-target flash + original-condition regression pass (or if GNU GDB / tools /
hardware are missing), report explicitly:
> **“代码层修复已完成，但尚未完成板端验证。”**
Never write “问题已解决” without real board regression evidence.

### Serial Resource Ownership & Cleanup Discipline

Before opening any serial port via `Serial Agent MCP`:
1. Call `get_serial_status` first and record whether a connection already existed (`user-owned` vs `agent-temporary`).
2. **Never close a user-owned connection** without explicit approval.
3. **Always close any temporary connection created by the Agent** (`disconnect_serial`) before finishing — including on timeout, empty output, CRC error, exception, or cancellation — then re-check `get_serial_status`. If cleanup fails, explicitly report failure rather than claiming the port is free.
4. If the user explicitly asks for **continuous monitoring**, keep the connection open, clearly report the active port/baud, and state how to disconnect later. Never rely on auto-reconnect.
5. **Enforcement Boundary**: `Serial Agent MCP` does not enforce an automatic OS release hook; MCP serial cleanup is governed by Skill discipline (unlike local single-process Python scripts that enforce `try/finally: close()` at execution level).

### Standard Debug Report Template (Use for Full `L3` / Closed-Loop Fixes; Keep `L1`/`L2` Concise)

```markdown
## 问题
## 复现条件
## 现场证据（注明通道、时间戳/缓冲范围、现场连续性与证据等级：CONFIRMED / HIGH_CONFIDENCE / SUSPECTED / UNKNOWN）
## 排除项
## 根因（严格按四级证据标注）
## 修改
## Build 结果（目标 Target、产物路径与 SHA256）
## Flash 结果（唯一 Flash Owner、校验与范围说明）
## 符号与运行身份关联
## 板端验证（原工况回归结果 / 未覆盖刺激）
## 最终结论
## 遗留风险与工具/探针释放状态
```

### Canonical Workflow Scenarios (Generic Config-Driven)

- **Scenario A (Intermittent RTOS Crash / HardFault)**: Check fault-scene continuity -> do NOT reset/reflash ->
  follow `firmware-debug-gdb` **`Preserve Attach`** (`gdb_server_start(maxAttempts=1, seggerLog=true)` -> `gdb_connect` ->
  `diagnose_crash` / `gdb_backtrace`) while preserving prior UART tail -> map `PC`/`LR`/`CFSR` against SHA256-matched ELF ->
  minimal patch -> release probe -> Build -> single-owner Flash & verify -> long-run original-load regression.
- **Scenario B (Bus/Protocol Read Mismatch, e.g., I2C ID Error)**: Collect existing UART/app logs ->
  isolate driver expectation vs bus signal -> request logic analyzer waveform if physical ACK/timing ambiguous ->
  minimal patch -> Build/Flash -> re-read ID + negative tests.
- **Scenario C (UART/USB Sporadic Drop or Post-Halt Stall)**: Capture bounded baseline via local monotonic-clock
  collector -> separate host/driver vs CPU/scheduler/DWT (`DEMCR.TRCENA`) causes -> run single-variable fix & bounded regression.

## 9. Core Discipline

- Evidence outranks guesswork; real board state outranks static code assumptions; tag every claim with its evidence grade.
- Choose channels by evidence lifetime and side effects, never blindly "UART first" or "Halt first".
- Keep `firmware-debug-workflow` and `firmware-debug-gdb` peer boundaries clear.
- One station, one active probe owner, one Flash Owner, and single-build provenance (`AXF`/`ELF` ↔ `HEX`/`BIN`).
- Report verification status in the user's language without mixing bilingual tags:
  - English: `[Offline Verified / Source Checked]`, `[Hardware Verified (Scoped Bench)]`, `[Not Hardware Verified]`
  - Chinese: `[已源码核对 / 离线检查通过]`、`[已真机验证（限定范围）]`、`[未真机验证]`
