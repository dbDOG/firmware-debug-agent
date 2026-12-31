# Hardware Safety & Preflight Architecture

## 1. Defense-in-Depth Layers

1. **Workspace & Path Confinement (`scripts/firmware_debug_paths.py`)**:
   - Rejects UNC network paths, `..` traversal in `sessionId` / `stationId`, NTFS Junction / symlink escapes out of `workspaceRoot`, and hardlink write-back into the debugging Skill repository.
   - Bounds `.agents/firmware-debug-env.json` discovery at the workspace root or `.git`.
2. **Multi-Target Strong Binding (`debug/targets/*.json`)**:
   - Whenever `debug/targets/*.json` exists, omitting `--project` / `--project-config` fails with `AMBIGUOUS_TARGET_PROFILE` instead of silently falling back to `debug/project.json`. Passing conflicting `--project` and `--project-config` values fails with `PROJECT_ARG_CONFLICT`.
   - Sessions bind `workspaceRoot`, `projectConfigPath`, `projectConfigSha256`, `keilProjectFile`, `targetName`, `device`, `hardwareRevision`, and `imageRole`; reusing a session across profiles or workspaces raises `TARGET_BINDING_MISMATCH`.
3. **4-Layer Offline Flash Image Verification (`scripts/check_flash_image.py`)**:
   - Layer 1: Workspace & Keil XML output path ownership.
   - Layer 2: Hardware-variant markers (`requiredMarkers` / `forbiddenMarkers`) inside ELF/AXF.
   - Layer 3: Exact `SHA-256` parity against profile expectations and session build provenance.
   - Layer 4: Real load addresses (ELF32 `PT_LOAD` `p_paddr`, Intel HEX linear/segment records + checksums, explicit-base `.bin`) validated against `flash.allowedRanges` and `flash.protectedRanges`.
4. **Bootloader Default No-Flash Lock**:
   - Profiles with `imageRole == "bootloader"` or `defaultFlashAllowed == false` return `BOOTLOADER_FLASH_DISABLED_BY_DEFAULT` unless explicitly unlocked with `--allow-bootloader-flash` AND matching same-build session provenance.
5. **3-Tier Symbol Trust Separation & Pre-Flashed Device Promotion (`scripts/check_symbols.py` & `preflight-gdb`)**:
   - Separates (a) ELF/DWARF structural validity, (b) current-source build freshness (`STALE_VS_HEAD` rejected), and (c) live board Flash parity across three honest grades:
     - `UNTRUSTED` (`--board-parity-level none`): source-level claims blocked; only explicit `--raw-hardware-only` inspection or an authorized zero-reset/zero-flash parity probe (`preflight-gdb --allow-parity-probe`) is permitted.
     - `PARTIALLY_VERIFIED` (`--board-parity-level partial-code-sample`): read-only `VTOR` + targeted machine-code sampling matched locally. Proves **local match ONLY** (`wholeFirmwareParityProven: false`) — never claim whole-firmware equality.
     - `TRUSTED` (`--board-parity-level full-image-verify` or `trusted-flash-record`): full Flash parity or verified same-session flash provenance.
   - **Never auto-reflash on mismatch**; always disclose that zero-reset SWD Attach pauses the CPU and runs SEGGER `InitTarget()` (which can modify debug registers).
6. **Timeout -> `UNKNOWN` Lock & Recovery (`scripts/session_record.py`)**:
   - A build/flash/GDB timeout does NOT prove failure or rollback. The session locks into `UNKNOWN` / `pendingOperation`, blocking further writes and forbidding automatic backend switching until child process exit and passive target evidence are confirmed via `resolve-recovery`.
7. **Non-Reset Attach, Zero-Flash-Write Breakpoints & `DEMCR` / `DWT` Resource Protection**:
   - Remember SEGGER `InitTarget()` can mutate `DEMCR` before explicit Halt (`demcrState.preAttachRaw` is always `"unknown"`).
   - Use safe RMW `DEMCR` cleanup (companion `jlink-mcp 0.8.0-fwdbg.2`) so `TRCENA` and `DWT->CYCCNT` are not disabled on detach.
   - Before placing breakpoints in Flash, pair `monitor flash breakpoints = 0`, `mem <flash_start> <flash_end> ro`, and **`set mem inaccessible-by-default off`** (so SRAM/MMIO/CoreDebug reads remain accessible while Flash software breakpoints are blocked), and use explicit `hbreak`.
8. **Serial Port Resource Ownership & Mandatory Release**:
   - Inspect `get_serial_status` before opening any serial port and classify ownership as `user-owned` (pre-connected) vs `agent-temporary` (opened by Agent).
   - **Never silently close a `user-owned` connection.** Always `disconnect_serial` an `agent-temporary` connection on normal completion, timeout, empty read, CRC error, or cancellation (unless the user explicitly requested continuous monitoring), and re-verify release via `get_serial_status`.
   - **Enforcement boundary**: Upstream `Serial Agent MCP` lacks a cross-session lease/atomic lock; ownership tracking is enforced by Skill rules and session records, NOT by an OS lock.
9. **Multi-MCP Instance Coexistence**:
   - Multiple Agent/MCP processes may coexist on one host (e.g., one assisting a remote machine while another accesses a local bench). Never treat process presence alone as physical probe/port occupancy, never preempt or kill external sessions, and stop safely whenever actual port/probe/COM contention is detected. Cross-process atomic hardware locking is not implemented in V1.0.
10. **Actuator & Power Safety Gate**:
    - Never halt, reset, or flash targets connected to live motors, heaters, or power stages without physical load isolation and explicit operator approval.
