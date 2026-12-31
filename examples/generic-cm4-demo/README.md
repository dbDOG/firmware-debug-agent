# Generic ARM Cortex-M4 Demo Example (`examples/generic-cm4-demo`)

> **Verification Status Disclaimer (`[Synthetic Offline Example / Not Compiled / Not Hardware Verified]`)**
>
> This directory is an **independent, original synthetic example** created purely to demonstrate `firmware-debug-agent` configuration layout, multi-variant target profiles, symbol/breakpoint/stepping concepts, and the Cortex-M `DEMCR.TRCENA` / `DWT->CYCCNT` teaching case.
>
> - It does **not** contain vendor HAL libraries, startup assembly, or compiled `.axf`/`.hex`/`.bin` binaries.
> - It has **not** been compiled by Keil/GCC or executed on physical hardware; only its JSON configuration schemas have been validated offline via `scripts/validate_configs.py`.

---

## 1. Directory Layout & Multi-Profile Isolation

```text
examples/generic-cm4-demo/
├── README.md                        # Walkthrough & unverified status disclaimer
├── src/
│   └── main.c                       # Synthetic Cortex-M4 heartbeat & DWT teaching example
├── debug/
│   └── targets/
│       ├── rev-a-app.json           # RevA Application profile (0x08004000..0x0803FFFF)
│       ├── rev-a-boot.json          # RevA Bootloader profile (defaultFlashAllowed=false)
│       └── rev-b-app.json           # RevB Application profile (distinct artifact markers)
└── station.demo.json                # Placeholder station template (copy to FIRMWARE_DEBUG_HOME/stations/)
```

Because `debug/targets/*.json` contains multiple profiles, all `firmware-debug-agent` helpers require explicit target selection and reject silent fallback (`AMBIGUOUS_TARGET_PROFILE`):
- JSON-config scripts (`validate_configs.py`, `check_station.py`, `check_symbols.py`, `check_flash_image.py`, `session_record.py`) accept **`--project` or `--project-config` interchangeably** (and reject conflicting values with `PROJECT_ARG_CONFLICT`).
- Keil build scripts (`discover_project.py`, `keil_build.py`) use `--project` for `.uvprojx`/`.uvproj` and `--project-config` for `debug/targets/<profile>.json`.

### Adapting `.uvprojx` Output Paths to `debug/targets/*.json`

When creating a real Keil project (`mdk/demo_app.uvprojx`) from these templates, align the Keil XML `<OutputDirectory>` and `<OutputName>` with `build.symbolFile` and `build.flashArtifact` in `debug/targets/<profile>.json`. For example, because `rev-a-app.json` declares:
- `build.projectFile`: `mdk/demo_app.uvprojx`
- `build.symbolFile`: `build/rev_a/demo_app.axf`
- `build.flashArtifact`: `build/rev_a/demo_app.hex`

your Keil Target `Demo_RevA_App` should either set `<OutputDirectory>..\build\rev_a\</OutputDirectory>` with `<OutputName>demo_app</OutputName>`, OR you should update `build.symbolFile` / `build.flashArtifact` to match your existing `.uvprojx` `<OutputDirectory>` (for instance `mdk/Objects/demo_app.axf`). Otherwise `discover_project.py` and Layer-1 `check_flash_image.py` will report an output-path mismatch.

## 2. Offline Configuration Validation

Run from the repository root:

```bash
python -B scripts/validate_configs.py \
  --project "examples/generic-cm4-demo/debug/targets/rev-a-app.json" \
  --station "examples/generic-cm4-demo/station.demo.json" --json

python -B scripts/validate_configs.py \
  --project-config "examples/generic-cm4-demo/debug/targets/rev-a-boot.json" \
  --station "examples/generic-cm4-demo/station.demo.json" --json
```

## 3. Walkthrough: Symbols, Hardware Breakpoints, Variables & Call Stacks

Once compiled with DWARF debug info (`-g`) for your own Cortex-M4 target board:

1. **Symbol Identity Gate**:
   - Run `scripts/check_symbols.py --elf <built.axf> --symbol demo_heartbeat_task --project <profile.json> --workspace <repo> --json`.
   - Confirm ELF32 DWARF sections (`.debug_info`, `.debug_line`), `SHA-256` match, and live board Flash parity (`TRUSTED` via full image verify / trusted flash record, or scoped `PARTIALLY_VERIFIED` via read-only `VTOR` + targeted code sampling).
2. **Symbols-Only Attach (`flash=false`)**:
   - `gdb_server_start(maxAttempts=1, seggerLog=true)` -> `gdb_connect(elfFile="<built.axf>")` (never pass `flash=true` during read-only inspection).
3. **Zero-Flash-Write Hardware Breakpoint**:
   - Protect Flash against software breakpoints while keeping SRAM/MMIO/CoreDebug readable:
     - `gdb_command("monitor flash breakpoints = 0")`
     - `gdb_command("mem 0x08000000 0x08040000 ro")`
     - `gdb_command("set mem inaccessible-by-default off")`
     - `gdb_command("set breakpoint auto-hw on")`
   - Place a hardware breakpoint after local variable initialization inside `demo_heartbeat_task()` (`gdb_command("hbreak *<addr_after_elapsed_init>")`), verify `info breakpoints` shows `hw breakpoint`, then `continue` + `gdb_wait`.
4. **Inspect Locals, Globals & Backtrace**:
   - `gdb_backtrace(full=true)` — confirm symbolized call chain `demo_heartbeat_task -> main`.
   - Locals: `gdb_command("info args")`, `gdb_command("info locals")` (`period_ms`, `elapsed_ms`, `is_due`).
   - Globals: `gdb_command("print g_tick_ms")`, `gdb_command("print g_heartbeat_count")`, `gdb_command("print g_demo_state")`.
5. **DWT Cycle-Counter Teaching Case**:
   - Compare `demo_dwt_delay_us_unsafe()` vs `demo_dwt_delay_us_safe()` in [src/main.c](src/main.c) alongside [docs/case-study-dwt-demcr-conflict.md](../../docs/case-study-dwt-demcr-conflict.md).
   - When exiting with `exitPolicy="leave-running"`, verify `demcrState.trcenaPreserved == true` so `DWT->CYCCNT` keeps running after detach.
