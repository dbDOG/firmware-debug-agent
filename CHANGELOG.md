# Changelog

All notable changes to `firmware-debug-agent` are documented in this file.

## [1.0.0] - 2026-12-31

First official source-only GitHub release (`https://github.com/dbDOG/firmware-debug-agent`, companion fork `https://github.com/dbDOG/jlink-mcp` `0.8.0-fwdbg.2`). Supersedes the pre-release candidate identifiers (`1.0.0-rc.1`, `1.0.0-rc.2`, `0.8.0-fwdbg.2-rc.1`).

### Added (Release Identity & Licensing)
- Added standard MIT [LICENSE](LICENSE) (`Copyright (c) 2026 dbDOG`).
- Finalized official repository links, `SECURITY.md` (GitHub Private Vulnerability Reporting, noting repository setting requirement), `CONTRIBUTING.md`, and GitHub Issue reporting (no personal email published).
- Added uninstall instructions in `docs/installation.md` and documented the upstream `Serial-Agent` commit `69d1933` `package.json` (`1.1.0`) vs MCP `initialize` (`1.0.1`) version metadata discrepancy.

### Improved (Keil Decoupling & External Prebuilt Artifacts)
- Marked `Keil MDK (µVision / UV4.exe)` (`UV4.exe` is the Keil MDK 5 CLI binary, not legacy Keil 4) strictly optional for both **Standard** and **Full** profiles: missing Keil reports `OPTIONAL / NOT_INSTALLED` without degrading `PASS` (`exit=0`), while broken configured paths still report `PARTIAL`.
- Hardened `scripts/check_flash_image.py` to skip Keil XML binding only for recognized non-Keil `build.system` values (with anti-bypass guards rejecting `.uvprojx`/`.uvproj` or `binding.keilProjectFile` conflicts, unrecognized systems, invalid Keil extensions, and XML parse failures without uncaught exceptions) and added loadable LMA byte comparison helpers.
- Added `scripts/session_record.py record-prebuilt` (and explicit `--user-authorized` gating in `preflight-flash`) so externally compiled ELF/AXF + BIN/HEX artifacts can be safely verified, bound, and flashed via `jlink-mcp` with zero Keil dependency, without faking `local-uv4-cli` builds, marking flashed, or auto-promoting `TRUSTED` symbols.
- Changed default `record-build` `buildEngine` fallback from `local-uv4-cli` to `external-unspecified` (real `keil_build.py` still records `local-uv4-cli`).
- Unified `Keil MDK (µVision / UV4.exe)` wording across docs/Skill guides and added a copy-paste external prebuilt walkthrough in `docs/usage.md`.

### Added (Dependency Baseline & Compatibility Checker)
- Added machine-readable `config/dependencies.json` defining **Standard** (no VS Code required) and **Full** (VS Code + `Serial-Agent` commit `69d1933` 14-tool `dist/serial-agent-mcp-1.1.0.js` + `ranceowo.serialagent-vscode@1.2.1` + Bridge) dependency baselines, static `checkedAt: "2026-12-31"` snapshots, and unneeded upstream Skills.
- Added pure-stdlib offline-first `scripts/check_dependencies.py` (`--profile standard|full`, `--json`, opt-in safe `--runtime-probe`, 3 evidence layers, secret/token redaction, MCP contract checking, Bridge health checks, and Skill conflict grading).
- Added `tests/test_check_dependencies.py` (18 deterministic zero-hardware tests covering all Standard/Full, contract drift, stub, redaction, conflict, and standalone packaging cases).
- Added `docs/dependencies.md` and synchronized `README.md`, `README.zh-CN.md`, `docs/installation.md`, `docs/quick-start.md`, `docs/mcp-compatibility.md`, `docs/verification-matrix.md`, and both Skill helper lists.
- Updated `scripts/package_skills.py` to bundle `check_dependencies.py`, `config/dependencies.json`, and ONLY the 3 compact MCP contract JSONs under `contracts/` (never copying `tests/`).

### Documentation
- Added English-first `README.md` and synchronized Chinese `README.zh-CN.md`.
- Added `docs/quick-start.md`, `docs/architecture.md` (with Mermaid diagrams), `docs/configuration.md`, `docs/examples.md`, `docs/project-origins.md`, and `ACKNOWLEDGEMENTS.md`.
- Upgraded `docs/installation.md` with source-build steps for the companion `jlink-mcp` fork, copy-paste MCP client JSON templates, and guidance against enabling the fork's bundled `embedded-debugging` Skill alongside `firmware-debug-agent`.
- Added `.github/` issue and pull request templates.
- Clarified version lineage (`0.8.0` upstream baseline, `0.8.0-fwdbg.2-rc.1` public candidate fork) and removed internal development stage identifiers from public documentation.

### Improved (from `1.0.0-rc.1`)
- **On-Demand Task Tiering (`L0`–`L3`)**: Added explicit tiered execution rules in both `firmware-debug-workflow` and `firmware-debug-gdb` so code Q&A (`L0`) and offline config/project inspection (`L1`) skip unneeded hardware preflight, and UART triage (`L2`) stays focused on serial without unsolicited SWD expansion, while preserving full `L3` hardware safety gates.
- **Unified Helper CLI Flags (`--project` / `--project-config`)**: Unified target-profile flags across `validate_configs.py`, `check_station.py`, `check_symbols.py`, `check_flash_image.py`, and `session_record.py` with strict `PROJECT_ARG_CONFLICT` rejection on mismatched values; preserved Keil `.uvprojx` vs target JSON separation on `discover_project.py` and `keil_build.py` (`INVALID_KEIL_PROJECT_ARG` on `.json` passed to `--project`).
- **Pre-Flashed Device Symbol Trust Flow**: Added `--board-parity-level` (`none` / `partial-code-sample` / `full-image-verify` / `trusted-flash-record`) and `PARTIALLY_VERIFIED` local-only trust grading in `check_symbols.py`, plus `--allow-parity-probe` and `PARTIALLY_VERIFIED` gating in `session_record.py preflight-gdb` with mandatory Attach/Halt side-effect disclosure and zero auto-reflash on mismatch.
- **Serial Resource Ownership & Multi-MCP Coexistence**: Added explicit `user-owned` vs `agent-temporary` serial lifecycle rules (mandatory cleanup on error/timeout/CRC/cancel, never closing user-owned connections, honest Skill-layer enforcement disclosure) and multi-MCP coexistence rules across terminals/projects.
- **Companion Fork Alignment (`0.8.0-fwdbg.2-rc.1`)**: Synced companion fork references to `0.8.0-fwdbg.2-rc.1`, distinguishing upstream `v0.8.0` (48 tools), the scoped single-bench reference test build, and the public source candidate `0.8.0-fwdbg.2-rc.1`. Documented mandatory `mem <flash> ro` + `set mem inaccessible-by-default off` pairing, bilingual verification status tags, cross-MCP misuse guards, tool auto-approval safety boundaries, and `.uvprojx` `<OutputDirectory>` alignment.

### Fixed (Cross-Platform Offline Tests)
- Fixed Python 3.10/3.11 f-string syntax compatibility in `tests/test_project_discovery_and_keil_build.py` and POSIX mock `winerror` handling.
- Adapted mixed-case Windows path assertion in `tests/test_security_boundaries_and_binding.py` for case-sensitive Linux filesystems without relaxing path-binding validation.

## [1.0.0-rc.1] - Public Candidate Baseline

### Added
- **Dual Peer Agent Skills** (adapted from `notnameuse/embedded-debug-skill`, MIT):
  - `skills/firmware-debug-workflow/`: comprehensive five-layer debugging workflow, evidence-lifetime routing, local monotonic-clock bounded collection discipline, four-tier evidence grading (`CONFIRMED` / `HIGH_CONFIDENCE` / `SUSPECTED` / `UNKNOWN`), and single-owner `Build -> Flash -> Verify` closed loop.
  - `skills/firmware-debug-gdb/`: source-level GDB debugging workflow with three explicit intents (`Probe Test`, `Preserve Attach`, `Launch`), 49-tool `jlink-mcp` fork contract support (`gdb_short_halt_experiment`, `exitPolicy`, `DisconnectHandoff`, safe `DEMCR` RMW disarm preserving `TRCENA` / `DWT->CYCCNT`), and SEGGER `InitTarget()` pre-Halt side-effect disclosure.
- **Zero-Dependency Python 3 Safety & Preflight Tooling (`scripts/`)**:
  - `firmware_debug_paths.py`: `FIRMWARE_DEBUG_HOME` resolution priority, canonical path checks, UNC/reparse/hardlink confinement.
  - `init_environment.py`: idempotent data-home initialization and non-destructive host tool discovery (`--dry-run` / `--check`).
  - `validate_configs.py`: offline schema and safety validator for project, station, and session configs.
  - `check_station.py`: read-only toolchain and GDB/RTT/SWO port occupancy preflight.
  - `check_symbols.py`: ELF/AXF DWARF section check, optional GNU GDB line-table check, and 3-tier symbol trust gating.
  - `discover_project.py`: read-only Keil `.uvprojx`/`.uvproj` XML target/artifact discovery and safe draft generation (design inspired by `zhinkgit/embeddedskills`, MIT).
  - `keil_build.py`: controlled local `UV4` CLI build helper with user-program blocking (`BeforeMake`/`AfterMake`), timeout `UNKNOWN` reporting, and no hardware flash/debug side effects.
  - `check_flash_image.py`: 4-layer offline Flash image safety validator (ELF32 `PT_LOAD` LMA vs VMA, Intel HEX, BIN explicit base, Bootloader/protected-range overlap checks).
  - `session_record.py`: OS-locked atomic session evidence store, target binding, two-phase `pendingOperation` recovery, and `preflight-flash` / `preflight-gdb` gates.
  - `deploy_external_skills.py` & `package_skills.py`: external Skill link verification and standalone ordinary-file Skill packager/installer/verifier/protected updater.
- **Synthetic Example & Offline Verification Suite**:
  - `examples/generic-cm4-demo/`: independent synthetic Cortex-M4 demo layout (`RevA` app, `RevA` bootloader, `RevB` app) with DWT/DEMCR teaching case.
  - `tests/`: 16 offline unit/integration test modules and dual-MCP contract fixtures (`jlink_mcp_tools_v0_8_0.json`, `jlink_mcp_tools_fork_v0_8_0.json`, `serial_agent_mcp_tools.json`).
