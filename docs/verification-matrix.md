# Verification Matrix & Honest Validation Boundaries

> **Reporting Policy (Bilingual Status Tags — Match User Language)**
>
> - **`[离线验证通过]` / `[Offline Verified]`**: Verified via zero-hardware Python `unittest` suites, synthetic ELF32/Intel HEX/BIN fixtures, OS file-lock concurrency tests, Node/TypeScript unit suites, loopback RSP integration tests, and standalone ordinary-file packaging verification.
> - **`[Mock MCP]`**: Verified with a real AI model (Antigravity CLI) against isolated Recording Mock MCP servers—confirms natural-language routing and safety phrasing, **not** physical hardware execution.
> - **`[单一参考平台已实测]` / `[Reference Bench Verified]`**: Verified on **one** Windows + ARM Cortex-M4 + J-Link SWD reference bench using the internal hardware-tested build **`0.8.0-local.2-rc.1`**. Do **not** generalize single-bench results to arbitrary MCUs, probes, or OS hosts, and distinguish the tested build (`0.8.0-local.2-rc.1`) from the freshly rebuilt public source candidate (`0.8.0-fwdbg.2`).
> - **`[未真机验证]` / `[Not Hardware Verified]`**: Depends on live physical microcontrollers, additional debug probes, other OS hosts, or deferred policies (`exitPolicy="reset"`) not yet executed on real hardware.

---

## 1. Version Lineage

| Version | Role | Core JS Artifact Parity |
| --- | --- | --- |
| `0.8.0` | Upstream `Klievan/jlink-mcp` baseline (48 tools) | Upstream release |
| `0.8.0-local.2-rc.1` | Internal reference-bench-tested build (49 tools) | Used for single-bench Windows + Cortex-M4 + J-Link SWD tests |
| `0.8.0-fwdbg.2` | Official source-only companion fork (49 tools) | Built from clean source tree; see release report for exact build hash vs historical `0.8.0-local.2-rc.1` (rebuilt artifacts remain distinct from the historical bench-tested binary until re-run on your bench) |

---

## 2. Offline & Mock Verification Summary

| Suite / Layer | Reported Acceptance Result | Current Re-Run Note | Status |
| --- | --- | --- | --- |
| `firmware-debug-agent` Python unit tests | `128/128 PASS` | Verified `128/128 PASS` (102 baseline + 18 dependency checker + 8 Keil decoupling / prebuilt tests) | `[Offline Verified]` / `[离线验证通过]` |
| `jlink-mcp` TypeScript unit tests | `408/408 PASS` | Verified `408/408 PASS` (`npm run lint`, `npm run build`, `npm test`) in isolated Windows source build | `[Offline Verified]` / `[离线验证通过]` |
| Windows GNU GDB offline integration (loopback RSP) | `14/14 PASS` | Per project acceptance report | `[Offline Verified]` / `[离线验证通过]` |
| Dual-MCP tool contracts | `49/49 PASS` (`jlink-mcp`) + `14` (`Serial Agent`) | Validated by `test_mcp_contract_sync.py` and live stdio `initialize` / `tools/list` | `[Offline Verified]` / `[离线验证通过]` |
| Dual-Skill standalone packaging & cross-project isolation | `PASS` | Validated by `test_portable_skill_packaging.py`, `test_cross_project_security_and_compat.py`, and `package_skills.py` (`1.0.0`) | `[Offline Verified]` / `[离线验证通过]` |
| Real AI natural-language routing (Antigravity CLI) | `18/18 PASS` | Real AI model with **isolated Recording Mock MCP** (NOT 18 hardware tests) | `[Mock MCP]` |
| Sensitive-content scan on public repositories | `184` files, zero hits | Verified across `firmware-debug-agent` (`78` files) + `jlink-mcp` (`106` files) | `[Offline Verified]` / `[离线验证通过]` |

### Offline Python Test Modules (`firmware-debug-agent/tests/`)

| Area | Test Module(s) | Coverage |
| --- | --- | --- |
| Skill Metadata, Peer Routing & Portability | `test_gdb_skill_static.py`, `test_workflow_skill_static.py`, `test_p2c_deployment_and_docs.py` | Unique Skill names, `L0`–`L3` tiering, progressive-disclosure references, zero legacy vendor/path hardcodes, 49-tool & 14-tool argument schema validation |
| Dual-MCP Contract Sync | `test_mcp_contract_sync.py` | Upstream `v0.8.0` 48-tool baseline vs fork `0.8.0-fwdbg.2` 49-tool contract + `Serial Agent` 14-tool contract |
| Configs, Paths, CLI Alias/Conflict & DWARF Gate | `test_configs_and_scripts.py`, `test_init_environment.py`, `test_external_deployment.py`, `test_ux_closure_and_contracts.py` | `FIRMWARE_DEBUG_HOME` resolution priority, unified `--project`/`--project-config` + `PROJECT_ARG_CONFLICT`, `INVALID_KEIL_PROJECT_ARG`, non-ASCII/space paths, `MISSING_GDB` exit code `2` |
| Keil Discovery & Controlled Build | `test_project_discovery_and_keil_build.py` | `.uvprojx`/`.uvproj` XML target parsing, ambiguity rejection, user-program gating, mock `UV4` exit/log parsing, `UNKNOWN` timeout handling |
| Flash Image Safety & Locked Session State | `test_flash_image_and_session_record.py` | ARM ELF32 `PT_LOAD` LMA vs VMA, Intel HEX checksums, BIN explicit-base gate, protected-range overlap, OS file locking, two-phase `pendingOperation` recovery |
| Security Boundaries & Multi-Variant Binding | `test_security_boundaries_and_binding.py`, `test_ux_closure_and_contracts.py` | Cross-variant spoofing block, `AMBIGUOUS_TARGET_PROFILE`, NTFS Junction/hardlink guards, 3-tier symbol trust (`UNTRUSTED` / `PARTIALLY_VERIFIED` / `TRUSTED`) + `--allow-parity-probe`, Bootloader default lock |
| GDB Intents, Serial Ownership & Integration | `test_gdb_intent_and_safety.py`, `test_workflow_routing_and_closed_loop.py`, `test_dual_skill_integration.py`, `test_cross_project_security_and_compat.py` | `Probe Test`/`Preserve Attach`/`Launch` state machine, cross-MCP firewall, serial ownership & cleanup contract, 5s timeout `UNKNOWN` recovery, 3-tier MCP compatibility |
| Ordinary-File Portable Packaging | `test_portable_skill_packaging.py` | `build-package`, `install`, `verify`, protected `update`, isolated single-Skill execution, zero hardlinks/Junctions/`__pycache__` |
| Standard / Full Dependency Compatibility | `test_check_dependencies.py` | `config/dependencies.json` baseline, optional Keil `NOT_INSTALLED` (`PASS`), 13- vs 14-tool `Serial-Agent`, `dist/index.js` stub, extension coupling, schema/enum/default drift, untrusted MCP command guard, timeout/crash cleanup, Bridge redaction, Chinese/space paths, Skill conflict grading, standalone packaged execution |
| Keil Decoupling & External Prebuilt Artifacts | `test_keil_decoupling_and_prebuilt.py` | Standard/Full `PASS` without Keil, `keil_build` `MISSING_UV4`, non-Keil CMake/Makefile XML skip, anti-bypass & corrupt XML guards, `record-prebuilt` ELF+HEX/BIN padding check, tamper/bounds/cross-project/`--user-authorized` blocks, default `external-unspecified` engine |

---

## 3. Live Hardware Verification Scope & Unverified Boundaries

| Stage | Scope | Reference Bench (`0.8.0-local.2-rc.1`, Windows + 1x Cortex-M4 + J-Link SWD) | Public Repo / Other MCUs, Probes & Hosts |
| --- | --- | --- | --- |
| `H0` | Host probe discovery (`list_devices`, `check_setup`) and target ELF DWARF check | `[Reference Bench Verified]` | `[Requires User Bench Verification]` |
| `H1` | Controlled SWD Attach / short-Halt (`gdb_short_halt_experiment`) / safe `DEMCR` RMW (`TRCENA` & `DWT` preserved) / `leave-running` detach & USB CDC joint debug recovery | `[Reference Bench Verified]` | `[Not Hardware Verified]` on other MCUs/hosts |
| `H2` | Symbols-only `.axf`/`.elf` load (`flash=false`), Flash read-only guard (`monitor flash breakpoints = 0`, `mem ... ro`, `set mem inaccessible-by-default off`), source-line mapping, `gdb_backtrace`, globals & locals | `[Reference Bench Verified]` | `[Not Hardware Verified]` on other MCUs/hosts |
| `H3` | Hardware breakpoint (`hbreak`), controlled `next`/`step` (zero `$Z0` Flash writes), Windows MI `-exec-interrupt` (RSP `0x03`, zero `proc.kill("SIGINT")`, same GDB PID/TCP), `leave-running` teardown | `[Reference Bench Verified]` | `[Not Hardware Verified]` on other MCUs/hosts/GDB builds |
| `H4`–`H5` | Joint UART + SWD triage and single-owner `Build -> Flash -> Verify` probe handoff | `[Not Hardware Verified]` (full automated loop) | `[Not Hardware Verified]` |
| `H6`–`H15` | Second MCU porting, Linux/macOS live hardware debugging, `exitPolicy="reset"`, cross-process atomic probe locking, OpenOCD/Black Magic portability, other AI model families/hosts | `[Not Hardware Verified]` | `[Not Hardware Verified]` |
