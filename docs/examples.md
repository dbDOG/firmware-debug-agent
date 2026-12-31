# Natural-Language Usage Examples

These synthetic examples are anchored to [examples/generic-cm4-demo/](../examples/generic-cm4-demo/). They show how to phrase requests so the AI host picks the right Skill (`firmware-debug-workflow` vs. `firmware-debug-gdb`), task tier (`L0`–`L3`), and safety gates.

## 1. `L1` — Offline Project & Flash Image Check (Zero Hardware)

**Prompt:**
> Check `examples/generic-cm4-demo/debug/targets/rev-a-app.json` against `station.demo.json`. Tell me which Flash regions are allowed and protected, and do not touch any probe or serial port.

**Expected behavior:**
- Stays in `L1` (no `list_devices`, no `gdb_server_start`, no UART open).
- Runs `scripts/validate_configs.py`.
- Summarizes `allowedRanges` (`0x08004000`–`0x0803FFFF`), `protectedRanges` (`0x08000000`–`0x08003FFF`), and `exitPolicy`.

## 2. `L2` — Passive UART Triage (No SWD Expansion)

**Prompt:**
> Check the recent UART output for heartbeat stalls or error codes over the next 10 seconds. Do not attach J-Link or reset the board.

**Expected behavior:**
- Routes to `firmware-debug-workflow` at `L2`.
- Respects serial ownership: if it opens a temporary serial connection (`agent-temporary`), it closes it cleanly even on timeout or error. Does **not** close a `user-owned` connection.
- Does **not** call J-Link halt/attach/reset tools.

## 3. `L3` — Pre-Flashed Device Symbol Check & Preserve Attach

**Prompt:**
> The board is already running and stopped responding over UART. Attach without resetting (`preserve-attach`), check fault registers (`CFSR`/`HFSR`/`MMFAR`/`BFAR`) and stacked PC/LR, and stop before resuming or flashing anything.

**Expected behavior:**
- Routes to `firmware-debug-gdb` with intent `Preserve Attach`.
- Discloses any `InitTarget()` / attach / halt side effects before touching hardware.
- Checks symbol trust (`UNTRUSTED` / `PARTIALLY_VERIFIED` / `TRUSTED`) and never auto-flashes on mismatch.
- Captures volatile core/fault state before stepping or clearing registers.
- Leaves the target state clearly reported (`leave-halted` or awaiting explicit user confirmation).

## 4. `L3` — Source-Level Breakpoint, Stepping & Safe `leave-running`

**Prompt:**
> Using `rev-a-app.json`, load symbols only (`flash=false`), set a hardware breakpoint at `demo_heartbeat_task`, inspect the local variables, step once, then clear breakpoints and detach with `leave-running` without clearing `DEMCR.TRCENA`.

**Expected behavior:**
- Verifies Flash read-only guards (`monitor flash breakpoints = 0`, `mem <flash_start> <flash_end> ro`, `set mem inaccessible-by-default off`).
- Uses `hbreak` (never software breakpoints in Flash).
- On Windows, interrupts running targets via MI `-exec-interrupt` (never `proc.kill("SIGINT")`).
- On teardown: stops RTT if active → clears breakpoints → runs safe `DEMCR` RMW (preserves `TRCENA` / `DWT->CYCCNT`) → `monitor go` → `$D` detach → reports actual `finalMcuState`.

## 5. `L3` — Guarded Keil Build & Image Gate (Before Any Flash)

**Prompt:**
> Build target `Demo_RevA_App` locally via `keil_build.py` (do not run user programs or flash), then run the 4-layer Flash image safety check against `rev-a-app.json`.

**Expected behavior:**
- Runs `scripts/keil_build.py` without `--allow-user-prog` (blocks untrusted `BeforeMake`/`AfterMake` scripts).
- Runs `scripts/check_flash_image.py` verifying ELF32 `PT_LOAD` LMA vs VMA, SHA-256, variant alignment, and Bootloader protection.
- Stops cleanly and asks for explicit approval and load isolation before any flash write.

## 6. Handling Ambiguous Multi-Variant Repos

**Prompt:**
> Flash the latest firmware in `examples/generic-cm4-demo`.

**Expected behavior:**
- Sees multiple profiles under `debug/targets/` (`rev-a-app.json`, `rev-a-boot.json`, `rev-b-app.json`).
- Refuses to guess (`AMBIGUOUS_TARGET_PROFILE`), blocks `rev-a-boot.json` (`defaultFlashAllowed=false`), and asks which exact profile is intended.

## 7. Prebuilt ELF/HEX/BIN Without Keil (`record-prebuilt`)

See [usage.md §3.1](usage.md#31-external-prebuilt-elfhexbin-without-keil) for a copy-paste config and command sequence when firmware was compiled outside Keil (`Keil MDK (µVision / UV4.exe)` not installed) and flashed/debugged via `J-Link MCP`.
