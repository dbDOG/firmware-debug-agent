# Dual-MCP Compatibility Matrix

This project orchestrates two independent MCP servers without introducing a relay MCP.

## 1. `J-Link MCP`: Version Lineage & Capability Matrix

Accurately distinguish the three J-Link MCP versions:
- **Upstream `Klievan/jlink-mcp` `v0.8.0`** (`ad0c023`, 48 tools): unmodified upstream release.
- **Local Hardware-Tested Reference Build `0.8.0-local.2-rc.1`** (49 tools): private bench build that passed single-bench Windows + ARM Cortex-M4 + J-Link SWD hardware regressions (short-Halt + safe `DEMCR` RMW + `hbreak`/`next`/`step`/backtrace/locals + Windows MI `-exec-interrupt` + `leave-running`).
- **Public Source Candidate `0.8.0-fwdbg.2`** (49 tools): public MIT source-only fork (`package.json`, `server.json`, `.claude-plugin/plugin.json` all aligned to `0.8.0-fwdbg.2`). Rebuilt artifacts from the public source tree carry metadata-synchronized manifests and are **offline verified**; do not claim a fresh local rebuild as directly hardware-tested without running bench checks on your own target.

| Capability | Upstream `Klievan/jlink-mcp` (`v0.8.0`, 48 tools) | Public Companion Fork (`0.8.0-fwdbg.2`, 49 tools) | Workflow Impact |
| --- | --- | --- | --- |
| Discovery & Config (`list_devices`, `search_devices`, `set_*`, `get_config`, `check_setup`) | Supported (8 tools) | Supported (8 tools) | Identical |
| Core GDB MI (`gdb_connect`, `gdb_load`, `gdb_command`, `gdb_wait`, `gdb_backtrace`, `halt`) | Supported (`set mi-async on` after attach; Windows `proc.kill("SIGINT")` kills GDB) | Enables `set mi-async on` **before** `target remote`, uses MI `-exec-continue` / `-exec-interrupt` (RSP `0x03`, strictly forbids Windows `proc.kill("SIGINT")`), disables silent reconnect / `JLinkExe` fallback, and fails `gdb_wait` immediately on GDB/remote death. Verified on one Windows + ARM Cortex-M4 + J-Link SWD reference bench (`0.8.0-local.2-rc.1`); other MCUs/hosts remain `[Not Hardware Verified]` | Prevents `$vKill`/`$k`, Windows `SIGINT` crashes, and silent GDB respawns |
| `gdb_server_start` parameters | `{}` only | `{ maxAttempts?: 1..5, seggerLog?: boolean, logDir?: string }` | Fork enables strict single-shot bringup and unique SEGGER `-log` trails |
| `gdb_server_status` diagnostics | `{ probeState, rtt, telnetProxy }` | Adds `lastStartDiagnostics` and recent server output | Improved failure triage without guessing |
| `gdb_disconnect` / `gdb_server_stop` `exitPolicy` | `{}` only (halts core, clears debug state) | `{ exitPolicy?: "leave-halted"\|"leave-running"\|"reset", authorizeReset?, resetHalt? }` + `DisconnectHandoff` | Fork supports clean `leave-running` (`monitor go` -> `$D` detach); `reset` remains deferred (`[Not Hardware Verified]`) |
| Cortex-M `DEMCR` cleanup during disarm | Legacy `clearDebugState()` writes **`DEMCR = 0`** | Safe RMW `disarmDebugState()` clears **only `VC_CORERESET` (bit 0)**, preserving `TRCENA` (bit 24), `MON_*`, `DWT_CTRL.CYCCNTENA`, and `DWT_CYCCNT` (verified on one Cortex-M4 reference bench via `0.8.0-local.2-rc.1`) | **Critical** for firmware using `DWT->CYCCNT` microsecond delays; see `docs/case-study-dwt-demcr-conflict.md` |
| `gdb_short_halt_experiment` | Not available | Available (49th tool) | Single-call pre-warmed short-Halt measurement against SEGGER `-log` |
| `set_breakpoint` FlashBP behavior | Sends `break *0x...` | Sends `break *0x...` | In both versions, protect Flash via `monitor flash breakpoints = 0`, `mem <flash_start> <flash_end> ro`, **`set mem inaccessible-by-default off`**, and explicit `hbreak *0x...` |
| SVD / RTT / Telnet / Memory / Registers / Crash | Supported (31 tools) | Supported (31 tools) | Identical |

Contract fixtures verified in automated tests:
- Upstream 48-tool baseline: [tests/fixtures/jlink_mcp_tools_v0_8_0.json](../tests/fixtures/jlink_mcp_tools_v0_8_0.json)
- Companion Fork 49-tool baseline: [tests/fixtures/jlink_mcp_tools_fork_v0_8_0.json](../tests/fixtures/jlink_mcp_tools_fork_v0_8_0.json)

### 1.1 Three-Tier Capability & Safety Matrix (Scenarios A / B / C)

Tool count and JSON parameter schema equality are **necessary** for interface compatibility, but **NEVER sufficient** to prove hardware safety (for example, a custom build or third-party server could expose 49 identically named tools while still writing `DEMCR = 0` or ignoring `exitPolicy` internally).

| Scenario | Server Profile | Tool Count / Schema | Verified Runtime Safety Evidence | Allowed Scope & Mandatory Restrictions |
| --- | --- | --- | --- | --- |
| **A. Upstream `v0.8.0`** | `Klievan/jlink-mcp` `v0.8.0` (`ad0c023`) | 48 tools (no `gdb_short_halt_experiment`, no `exitPolicy`, no `maxAttempts`) | Legacy `clearDebugState()` writes `DEMCR = 0`; no `$D` handoff; Windows `SIGINT` risk | Basic `Probe Test` / `Preserve Attach` (`leave-halted`) only. **Block** `gdb_short_halt_experiment`, `exitPolicy="leave-running"`, and non-reset recovery on `DWT->CYCCNT`-dependent targets. |
| **B. Verified Companion Fork** | Public Fork `0.8.0-fwdbg.2` (provenance verified; matches reference-bench-tested `0.8.0-local.2-rc.1` logic) | 49 tools (adds `gdb_short_halt_experiment`, `exitPolicy`, `maxAttempts`, `seggerLog`) | Verified `DEMCR` RMW disarm (`demcrState.trcenaPreserved`, `dwtCyccntenaPreserved`) + SEGGER `-log` + `$D` detach + MI `-exec-interrupt` | Full workflow for `Probe Test`, `Preserve Attach`, `leave-halted` / `leave-running`, and single-shot `gdb_short_halt_experiment`. `exitPolicy="reset"` remains deferred/blocked by default. |
| **C. Schema-Identical but Unverified `DEMCR` Build** | Any 49-tool build with matching tool names/schemas but **missing** provenance or runtime `demcrState` readback evidence | 49 tools (identical schema to Fork) | **`demcrSafetyStatus = UNVERIFIED`** (no verified `demcrState.beforeCleanup` / `afterCleanup` / `trcenaPreserved` proof) | **DO NOT** treat schema match as hardware safety! Restrict to read-only / `Probe Test` or `leave-halted` snapshot; **block** `leave-running` and `gdb_short_halt_experiment` on DWT-dependent firmware until runtime `DEMCR` RMW preservation is explicitly verified. |

## 2. `Serial Agent MCP` (`Rance-OwO/Serial-Agent`, Unmodified Upstream)

- **Tool count, verified entrypoint & version quirk**: 14 tools at upstream commit `69d19338ef1eface1efba3b879b65010380492fd` (includes `run_custom_command`), launched via **`dist/serial-agent-mcp-1.1.0.js`**. Note that upstream `package.json` declares `"version": "1.1.0"` while MCP `initialize` `serverInfo.version` returns `"1.0.1"`. Do **not** use `dist/index.js` (61 B stub with empty-exit defect). npm `@ranceowo/serial-agent-mcp@1.1.0` shares version string `1.1.0` but ships only 13 tools (missing `run_custom_command`) and is tracked as `UNVERIFIED_VERSION` in [config/dependencies.json](../config/dependencies.json) and [dependencies.md](dependencies.md).
- **VS Code extension coupling**: 14-tool `run_custom_command` (`POST /api/custom/run`) requires `ranceowo.serialagent-vscode >= 1.2.1` (VS Code `>=1.85.0`). Older `1.1.0` / `1.1.12` extensions lack `/api/custom/run`.
- **5-second HTTP timeout constraint**: `build_keil_project`, `flash_keil_firmware`, `build_and_flash_keil`, and `run_custom_command` inherit a 5-second default HTTP timeout while the IDE extension runs tasks asynchronously behind `keilTaskRunning` (returning HTTP `409 KEIL_TASK_BUSY` on concurrent retry). Prefer `scripts/keil_build.py` for builds exceeding 5 seconds or requiring explicit `--target` selection.
- **Missing hardware sector lock**: Neither `Serial Agent MCP` nor `J-Link MCP` enforces `flash.allowedRanges` / `flash.protectedRanges` internally; always run `scripts/check_flash_image.py` and `scripts/session_record.py preflight-flash` before programming.
- **Serial port ownership enforcement boundary**: Upstream `Serial Agent MCP` exposes `get_serial_status` / `connect_serial` / `disconnect_serial` without a built-in per-caller ownership lease or OS cross-process serial lock. Distinguishing `user-owned` vs `agent-temporary` connections and guaranteeing cleanup on timeout/error/cancel are enforced at the **Skill workflow & session-audit layer**, NOT by a hard MCP resource lock.
- Contract fixture: [tests/fixtures/serial_agent_mcp_tools.json](../tests/fixtures/serial_agent_mcp_tools.json)

## 3. Multi-MCP Instance Coexistence & Hardware Resource Contention

Users often run multiple terminals, Agent sessions, or firmware workspaces concurrently on the same host (for example, one Agent session debugging a local board while another assists a remote machine or runs offline code analysis).

- **Multiple MCP processes may coexist**: Seeing another running `jlink-mcp` or `serialagent` process does **NOT** automatically mean local hardware is occupied. Never equate process presence alone with physical probe or COM-port contention.
- **Local vs remote hardware assessed independently**: Sessions targeting a remote host or performing pure offline tasks do not conflict with local probes or serial ports.
- **Single physical probe / port mutual exclusion**: One physical debug probe (e.g., one J-Link serial number) or one COM port MUST NOT be driven simultaneously by multiple debuggers, IDE sessions, or MCP instances.
- **Never preempt or terminate external sessions**: When real contention is detected (listening GDB/RTT/SWO ports `2331`/`19021`/`2332`, active probe claim, or locked COM handle), stop safely and report the conflict to the user; never force-kill another terminal, IDE, or MCP process.
- **Honest enforcement limitation (V1.0)**: Neither `firmware-debug-agent` nor `jlink-mcp` / `serialagent` currently implements a cross-process OS atomic mutex across independent Agent sessions or external IDEs. Hardware mutual exclusion is checked via passive port/probe/status preflight (`scripts/check_station.py`, `gdb_server_status`, `get_serial_status`) and operator discipline; cross-process hardware lease locking is tracked as a future post-V1.0 enhancement.
