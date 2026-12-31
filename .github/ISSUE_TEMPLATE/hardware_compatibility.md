---
name: Hardware Compatibility Report
about: Share verified or failing results on a new MCU, probe, OS, or toolchain
title: "[Compat]: "
labels: compatibility
---

## Platform Details
- Host OS & version:
- MCU family / architecture: (e.g., Cortex-M4, Cortex-M33 — avoid private product names)
- Debug probe: (e.g., J-Link / OpenOCD / Black Magic)
- Toolchain / GDB version:
- `jlink-mcp` version / commit:

## Tested Stages
- [ ] `H0` Discovery & ELF DWARF check
- [ ] `H1` Attach / Short-Halt / `DEMCR` preservation / `leave-running`
- [ ] `H2` Symbols-only load, backtrace, globals & locals
- [ ] `H3` Hardware breakpoint, stepping, async interrupt
- [ ] `H4`–`H5` Joint UART + SWD / Build-Flash-Verify handoff

## Observations & Limitations
Describe what passed, what failed, and any host/MCU-specific quirks.

## Privacy Check
- [ ] No real serial numbers, schematics, private paths, or proprietary logs are included.
