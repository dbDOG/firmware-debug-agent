# Troubleshooting Guide

## 1. `MISSING_GDB` (Exit Code 2)
- **Cause**: `arm-none-eabi-gdb` (or `gdb-multiarch`) is not configured in `station.json` (`tools.gdbPath`) and not found in `PATH`.
- **Fix**: Install Arm GNU Toolchain externally, set `tools.gdbPath` in `<FIRMWARE_DEBUG_HOME>/stations/<station>.json`, and re-run `python -B scripts/check_station.py --intent preserve-attach --json`.

## 2. `AMBIGUOUS_TARGET_PROFILE` & CLI Flag Conflicts (`PROJECT_ARG_CONFLICT` / `INVALID_KEIL_PROJECT_ARG`)
- **`AMBIGUOUS_TARGET_PROFILE`**: `debug/targets/*.json` exists in your firmware workspace, so implicit fallback to `debug/project.json` is disabled for safety. Pass `--project` or `--project-config debug/targets/<your-profile>.json` explicitly.
- **`PROJECT_ARG_CONFLICT`**: Both `--project` and `--project-config` were passed with different paths to a JSON-config script (`validate_configs.py`, `check_station.py`, `check_symbols.py`, `check_flash_image.py`, `session_record.py`). Supply only one path or identical paths.
- **`INVALID_KEIL_PROJECT_ARG`**: A `.json` file was passed to `--project` on `discover_project.py` or `keil_build.py`. On those two scripts, `--project` is reserved for the Keil `.uvprojx`/`.uvproj` file and `--project-config` takes the target debug JSON.

## 3. `PORT_OCCUPIED` on `2331` / `19021` / `2332` & Multi-MCP Coexistence
- **Cause**: Another `JLinkGDBServer`, IDE debugger (Keil uVision), or active probe session is listening on the GDB/RTT/SWO ports.
- **Multi-MCP clarification**: Having another `jlink-mcp` or `serialagent` process running on the same host (for example, another terminal assisting a remote machine or performing offline analysis) is **normal** and does NOT by itself indicate local hardware contention. Only actual listening ports, active probe claims, or open local COM handles block execution.
- **Fix**: Close any competing local debug session cleanly; never blindly force-kill unknown processes or preempt another active debugging session.

## 4. `KEIL_USER_PROG_BLOCKED` or `UV4_ELEVATION_REQUIRED`
- **User programs blocked**: Inspect `BeforeCompile` / `BeforeMake` / `AfterMake` commands reported by `discover_project.py`. Only pass `--allow-user-prog` to `keil_build.py` after verifying those commands cannot escape the workspace or access hardware unexpectedly.
- **Elevation required (`WinError 740`)**: On Windows, `UV4.exe` may have `RUNASADMIN` set in Compatibility settings (`AppCompatFlags\Layers`), preventing non-elevated subprocess execution. Remove unnecessary admin-only compatibility flags or run from an appropriately authorized build environment.

## 5. `Serial Agent` 5-Second Timeout & `409 KEIL_TASK_BUSY`
- **Cause**: `Serial Agent MCP` defaults to a 5-second HTTP request timeout on Keil build/flash calls while the IDE task keeps executing.
- **Fix**: Do NOT immediately retry or switch to `J-Link MCP` `flash`. Treat session state as `UNKNOWN`, wait for the background task to complete, inspect disk artifact `SHA-256` and passive UART output, and use `scripts/keil_build.py` for builds longer than 5 seconds.

## 6. Target Freezes Immediately After GDB Detach (`DWT->CYCCNT` Stall)
- **Cause**: Unpatched debuggers (including upstream `jlink-mcp v0.8.0` `clearDebugState()`) write `DEMCR = 0` on disconnect, clearing `DEMCR.TRCENA` (bit 24) and freezing `DWT->CYCCNT`. Any firmware microsecond delay loop polling `DWT->CYCCNT` without a timeout will hang.
- **Fix**: Use the companion `jlink-mcp` fork (`0.8.0-fwdbg.2`) with safe `DEMCR` RMW disarm (`demcrState.trcenaPreserved == true`), and defensively check/re-enable `TRCENA` or add bounded loop guards in firmware delay helpers. See [docs/case-study-dwt-demcr-conflict.md](case-study-dwt-demcr-conflict.md).

## 7. Windows GDB Async Interrupt & `SIGINT` Termination
- **Root cause on upstream `v0.8.0`**: Calling `ChildProcess.kill("SIGINT")` on Windows (`win32`) invokes `TerminateProcess` under Node.js/libuv, killing the GNU GDB process instead of interrupting the running MCU.
- **Fix in `0.8.0-fwdbg.2`**: Enables `set mi-async on` before `target remote`, dispatches `-exec-continue`, and interrupts via MI `-exec-interrupt` (RSP `0x03`) on the same GDB PID & TCP connection, strictly forbidding `proc.kill("SIGINT")` on Windows and refusing silent reconnect/`JLinkExe` fallback.
- **Verification scope**: Verified on one Windows + ARM Cortex-M4 + J-Link SWD reference bench (`0.8.0-local.2-rc.1`) and 14 offline Windows GNU GDB + RSP loopback scenarios; other MCUs, probes, and GDB builds remain `[Not Hardware Verified]`.

## 8. `mem <flash_start> <flash_end> ro` Blocks SRAM / MMIO / CoreDebug Reads
- **Cause**: Defining a single GDB memory region (`mem <flash_start> <flash_end> ro`) defaults `mem inaccessible-by-default` to `on` in GNU GDB, causing reads outside Flash (such as SRAM variables, `0xE000ED00` SCB/CoreDebug, or peripheral MMIO) to fail with `Cannot access memory at address ...`.
- **Fix**: Always pair `mem <flash_start> <flash_end> ro` with **`set mem inaccessible-by-default off`** (alongside `monitor flash breakpoints = 0` and `set breakpoint auto-hw on`).

## 9. Keil `.uvprojx` `<OutputDirectory>` vs `debug/targets/*.json` Path Alignment
- **Cause**: `discover_project.py` and Layer-1 `check_flash_image.py` compare the Keil XML `<OutputDirectory>` and `<OutputName>` inside `.uvprojx`/`.uvproj` against `build.symbolFile` and `build.flashArtifact` in `debug/targets/<profile>.json`. If the `.uvprojx` outputs to `.\Objects\app.axf` while `debug/targets/<profile>.json` points to `build/rev_a/demo_app.axf`, artifact ownership checks will flag a mismatch.
- **Fix**: Align `build.symbolFile` and `build.flashArtifact` in your target JSON with the actual relative path resolved from `<uvprojx_dir>/<OutputDirectory>/<OutputName>.axf|.hex` (or update the Keil target's Output tab to emit into the configured build folder), then re-run `scripts/discover_project.py --project-config <profile.json> --json`.
