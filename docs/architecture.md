# Architecture

`firmware-debug-agent` separates **reasoning workflows** (Agent Skills), **deterministic offline safety checks** (Python 3 scripts), and **hardware I/O** (two independent MCP servers). No relay or wrapper MCP sits between the AI host and the probe/serial servers.

## 1. System Topology & Data Links

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-en-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/architecture-en-light.svg">
  <img alt="firmware-debug-agent system architecture showing the AI coding host loading two peer Skills and Python scripts while calling dbDOG/jlink-mcp and optional Serial-Agent MCP directly" src="assets/architecture-en-light.svg" width="100%">
</picture>

Detailed component & protocol view:

```mermaid
flowchart TB
    Dev["Embedded Developer<br/>(Natural Language)"] --> Host["AI Coding Host<br/>(Claude Code / Codex / Cursor / Antigravity)"]

    subgraph FDA["firmware-debug-agent"]
        direction TB
        WF["Skill: firmware-debug-workflow<br/>Evidence routing, 5-layer triage,<br/>Build -> Flash -> Verify"]
        GDB_S["Skill: firmware-debug-gdb<br/>Probe Test / Preserve Attach / Launch,<br/>Safe teardown"]
        PY["12 Deterministic Python 3 Scripts<br/>(Stdlib only, offline gates, dep checks & OS locks)"]
        CFG["3-Layer Config & State<br/>Project / Station / Session"]
    end

    Host --> WF
    Host --> GDB_S
    WF --> PY
    GDB_S --> PY
    PY --> CFG

    subgraph MCP["Independent MCP Servers (No Relay Gateway)"]
        SA["Serial Agent MCP<br/>(Upstream: Rance-OwO/Serial-Agent)<br/>14-tool contract"]
        JL["J-Link MCP Fork<br/>(0.8.0-fwdbg.2)<br/>49-tool contract"]
    end

    Host -->|stdio / MCP| SA
    Host -->|stdio / MCP| JL

    subgraph HostTools["Host Toolchains (User-Installed, Never Bundled)"]
        KEIL["Keil MDK (µVision / UV4.exe)<br/>Optional + IDE Bridge"]
        ARMGDB["Arm GNU GDB<br/>(arm-none-eabi-gdb)"]
        SEGGER["SEGGER J-Link Pack<br/>(JLinkGDBServerCL / JLinkExe)"]
    end

    HW["Target MCU Board"]

    SA -->|Build/Flash bridge| KEIL
    SA -->|UART / USB CDC stream| HW
    JL -->|MI2 over stdio| ARMGDB
    ARMGDB -->|TCP RSP :2331| SEGGER
    JL -->|SWD / RTT / Flash| SEGGER
    SEGGER -->|SWD debug link| HW
    PY -.->|Controlled CLI build| KEIL
    PY -.->|Offline DWARF check| ARMGDB
```

### Physical & Protocol Separation
- **SWD control/debug link**: `AI Host -> J-Link MCP -> arm-none-eabi-gdb (MI2) / JLinkGDBServerCL (TCP RSP :2331) -> J-Link Probe -> Target MCU (SWD)`.
- **UART / USB CDC data link**: `AI Host -> Serial Agent MCP -> OS Serial / USB CDC Port -> Target MCU`.
- **Compile & offline validation link**: `Python scripts -> Keil MDK (µVision / UV4.exe) CLI (optional, gated)` and `Python scripts -> ELF32/HEX/BIN parsers + loadable-content comparator + optional arm-none-eabi-gdb line-table check`. Compilation, hardware flashing, online debugging, and serial communication are decoupled; GCC/CMake/EIDE automated build engines are not built-in.

## 2. Two Peer Skills (No Hidden Coupling)

Both Skills sit as peers under the AI host. Neither programmatically invokes the other:

- **`firmware-debug-workflow`**: Owns multi-channel fault triage (`UART` / `RTT` / `GDB`), evidence-lifetime routing, five-layer root-cause analysis, minimal safe patching, and single-owner `Build -> Flash -> Verify` closed loops.
- **`firmware-debug-gdb`**: Owns explicit source-level GDB sessions (`Probe Test`, `Preserve Attach`, `Launch`), hardware breakpoints/watchpoints, variable/stack/SVD inspection, `gdb_short_halt_experiment`, and safe teardown (`exitPolicy` + `DisconnectHandoff`).

## 3. Three-Layer Configuration & State Isolation

| Layer | Location | Committed to Git? | Contents |
| --- | --- | --- | --- |
| **Project Config** | `debug/project.json` or `debug/targets/<profile>.json` | Yes | MCU name, arch, build Target, ELF/AXF path, Flash allowed/protected ranges, Bootloader lock, default `exitPolicy` |
| **Station Config** | `<FIRMWARE_DEBUG_HOME>/stations/<station>.json` | **No** (machine-private) | Probe interface/speed/optional serial, UART identity, host paths (`keilPath`, `jlinkInstallDir`, `gdbPath`), local ports |
| **Session Record** | `<FIRMWARE_DEBUG_HOME>/sessions/<run-id>.json` | **No** (runtime audit) | OS-file-locked binding to workspace/profile/station, SHA-256 build/flash provenance, two-phase `pendingOperation`, `final.mcuState` |

`FIRMWARE_DEBUG_HOME` resolution order:
1. Explicit `--data-home` CLI argument
2. `FIRMWARE_DEBUG_HOME` environment variable
3. Workspace `.agents/firmware-debug-env.json` (lookup stops at `.git`)
4. `<USER_HOME>/.firmware-debug`

## 4. `L0`–`L3` Task Tiering & Safe State Machine

To avoid unnecessary preflight overhead on simple requests while keeping strict gates on hardware actions:

- **`L0` (Code / Concept Q&A)**: Read-only; no station/MCP/hardware checks.
- **`L1` (Offline Config / Project Inspection)**: Runs pure offline validators only.
- **`L2` (UART / Passive Log Triage)**: Focuses on Serial Agent; no unsolicited SWD attach.
- **`L3` (Live Hardware / Flash / GDB)**: Requires full station preflight, symbol/image gates, explicit user approval, and locked session tracking.

```mermaid
stateDiagram-v2
    [*] --> PRECHECK: L3 request
    PRECHECK --> CONNECT: Configs, ports & symbol/image gates PASS
    PRECHECK --> [*]: BLOCKED (fix offline first)
    CONNECT --> CAPTURE: Single-shot GDB Server + attach
    CAPTURE --> DEBUG: Volatile fault/core state recorded
    DEBUG --> VERIFY: Breakpoint / step / inspect complete
    DEBUG --> UNKNOWN: TIMEOUT or dropped TCP session
    UNKNOWN --> TEARDOWN: Freeze writes/flash; inspect passive state only
    VERIFY --> TEARDOWN: Clear breakpoints + safe DEMCR RMW
    TEARDOWN --> [*]: exitPolicy applied ($D detach, leave-running / leave-halted)
```

## 5. Honest Security & Enforcement Boundaries

Each layer enforces different guarantees—never confuse prompt rules with hardware locks:

| Layer | Can Enforce | Cannot Enforce |
| --- | --- | --- |
| **Agent Skills (`SKILL.md`)** | Reasoning order, intent selection, disclosure rules, recommending preflight checks | Cannot physically block an AI host in unrestricted auto-approve mode from calling raw MCP tools |
| **Python Offline Scripts (`scripts/`)** | Deterministic schema checks, ELF/HEX/BIN load-address & Bootloader overlap rejection, SHA-256 provenance, OS file-locked session records, path confinement | Cannot intercept direct MCP calls made outside the scripts or lock probes held by external IDEs |
| **Companion `jlink-mcp` Fork (`0.8.0-fwdbg.2`)** | Single-shot GDB server startup, safe `DEMCR` RMW disarm, ordered `$D` detach without `$vKill`, Windows MI `-exec-interrupt` without `SIGINT`, honest `UNKNOWN` reporting | Does not provide a cross-process OS atomic probe mutex across independent MCP processes or external IDEs in this release |
| **Physical Hardware & Operator** | Hard load isolation (motors/heaters/power stages), host tool-approval prompts, single-operator probe discipline | — |
