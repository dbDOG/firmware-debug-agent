# Dependency Baseline & Compatibility Guide

This guide defines the **Standard** and **Full** installation profiles for `firmware-debug-agent` (`1.0.0`), lists official third-party download sources and verified versions, identifies upstream Skills you should **not** reinstall, explains how to run `scripts/check_dependencies.py`, and establishes long-term maintenance rules.

> **Point-in-Time Snapshot Notice**: All `upstreamLatest` entries in [config/dependencies.json](../config/dependencies.json) were checked statically on **`2026-12-31`**. They are **not** live registry queries. Installed versions on your machine are detected only at runtime and are never committed to the public manifest.

---

## 1. Standard vs Full Installation Profiles

| Component | Standard Profile (No VS Code) | Full Profile (+ VS Code Serial-Agent) | Notes |
| --- | :---: | :---: | --- |
| `firmware-debug-agent` (`1.0.0`) | Required | Required | Main repo, config templates, offline scripts |
| `firmware-debug-workflow` (`1.0.0`) | Required | Required | Peer triage & closed-loop workflow Skill |
| `firmware-debug-gdb` (`1.0.0`) | Required | Required | Peer source-level GDB workflow Skill |
| Python (`>=3.10`, stdlib only) | Required | Required | Zero `pip` packages |
| Node.js & npm (`>=18.0.0`) | Required | Required | Build and run MCP servers |
| `jlink-mcp` companion fork (`0.8.0-fwdbg.2`, 49 tools) | Required | Required | Source-only sibling repo; do **not** use `npx -y jlink-mcp` |
| SEGGER J-Link Software Pack (`V7.x / V8.x`) | Required | Required | Vendor binary (`JLinkGDBServerCL`), never bundled |
| Arm GNU GDB (`>=12.0`, ref `14.3.rel1`) | Required | Required | Required for source-level GDB & DWARF checks |
| Keil MDK (`µVision / UV4.exe`) | Optional (`NOT_INSTALLED` ok) | Optional (`NOT_INSTALLED` ok) | Project-specific only; `UV4.exe` is the Keil MDK 5 CLI executable (not Keil 4) |
| Visual Studio Code (`>=1.85.0`) | **Not required** | Required | Hosts `ranceowo.serialagent-vscode` |
| `Serial-Agent MCP` (`69d1933`, 14 tools) | **Not required** | Required | Entrypoint `dist/serial-agent-mcp-1.1.0.js` |
| `ranceowo.serialagent-vscode` (`1.2.1`) | **Not required** | Required | Provides `POST /api/custom/run` & Bridge |
| Serial-Agent Bridge (`~/.serialagent/bridge.json`) | **Not required** | Required | Extension-managed; contains sensitive auth token |

**Key distinction**: Compilation, hardware flashing, online debugging, and serial communication are **four decoupled modules**. Choose **Standard** if you only need offline safety gates and SWD/GDB debugging without VS Code. Choose **Full** when you also need UART/USB CDC log capture or IDE-bridged operations via `Serial Agent MCP`. Neither profile requires `Keil MDK (µVision / UV4.exe)` (`UV4.exe` is Keil MDK 5's CLI binary, not legacy Keil 4). If you already built valid ELF/AXF and BIN/HEX artifacts in another IDE/toolchain, see the prebuilt non-Keil walkthrough in [usage.md](usage.md#31-external-prebuilt-elfhexbin-without-keil). GCC/CMake/EIDE automated build engines are **not** built-in (read-only project detection hints only).

---

## 2. What Works With Only the Main Repository

Cloning only `firmware-debug-agent` with **Python 3.10+** (zero MCP servers, zero VS Code, zero hardware) supports:

- `L0` plain code/firmware Q&A and `L1` offline source review.
- Keil `.uvprojx`/`.uvproj` XML discovery and `userPrograms` detection (`scripts/discover_project.py`).
- Project/station/session schema validation (`scripts/validate_configs.py`).
- Runtime directory initialization preview and health checks (`scripts/init_environment.py`).
- Offline Flash image address/SHA-256/Bootloader range checks (`scripts/check_flash_image.py`).
- Session lock and `preflight-flash` / `preflight-gdb` state gating (`scripts/session_record.py`).
- Offline dependency baseline auditing (`scripts/check_dependencies.py`).
- Standalone Skill packaging and verification (`scripts/package_skills.py`).
- Full offline unit test suite (`python -B -m unittest discover -s tests -q`).

---

## 3. Official Sources, Verified Versions & Download URLs

| Component | Relationship | Recommended / Verified Baseline | Official Source & Download URL |
| --- | --- | --- | --- |
| `firmware-debug-agent` | Self | `1.0.0` | `https://github.com/dbDOG/firmware-debug-agent` |
| `jlink-mcp` companion fork | Companion Fork (MIT) | `0.8.0-fwdbg.2` (49 tools; public rebuild offline-verified; core JS matches bench-tested `0.8.0-local.2-rc.1`) | `https://github.com/dbDOG/jlink-mcp` (fork of `https://github.com/Klievan/jlink-mcp` `v0.8.0` / `ad0c023`) |
| `Serial-Agent MCP` | Runtime Dependency (unmodified upstream) | Commit `69d19338ef1eface1efba3b879b65010380492fd` (`1.1.0+git.69d1933`, **14 tools**, entrypoint **`dist/serial-agent-mcp-1.1.0.js`**) | [Source archive (`69d1933`)](https://github.com/Rance-OwO/Serial-Agent/archive/69d19338ef1eface1efba3b879b65010380492fd.zip) |
| `Serial Agent` VS Code Extension | Runtime Dependency | `ranceowo.serialagent-vscode@1.2.1` (VS Code `>=1.85.0`) | [Marketplace](https://marketplace.visualstudio.com/items?itemName=ranceowo.serialagent-vscode) / [VSIX `1.2.1`](https://ranceowo.gallerycdn.vsassets.io/extensions/ranceowo/serialagent-vscode/1.2.1/1787399540363/Microsoft.VisualStudio.Services.VSIXPackage) |
| Python | Host Toolchain | `>=3.10` (stdlib only) | [python.org/downloads](https://www.python.org/downloads/) |
| Node.js & npm | Host Toolchain | `>=18.0.0` | [nodejs.org/en/download](https://nodejs.org/en/download) |
| SEGGER J-Link Software Pack | Host Toolchain (proprietary) | `V7.x / V8.x` (reference `V8.94`) | [segger.com/downloads/jlink](https://www.segger.com/downloads/jlink/) |
| Arm GNU Toolchain GDB | Host Toolchain (GPLv3) | `>=12.0` (reference `14.3.rel1`) | [Arm GNU Toolchain Downloads](https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads) |
| Keil MDK (`µVision / UV4.exe`) | Optional Toolchain (proprietary) | Keil MDK v5 (`UV4.exe` CLI; legacy Keil 4 is NOT required) | [keil.com/download/product](https://www.keil.com/download/product/) |
| Visual Studio Code | Full Profile Only | `>=1.85.0` | [code.visualstudio.com/download](https://code.visualstudio.com/download) |

> **Critical Entrypoint, Version Quirk & Coupling Warnings**
> - **Do NOT use `dist/index.js`** in `Serial-Agent`: it is a 61-byte stub that can silently exit empty. Always launch **`dist/serial-agent-mcp-1.1.0.js`**.
> - **Upstream `package.json` vs `initialize` version discrepancy**: In `Rance-OwO/Serial-Agent` commit `69d19338ef1eface1efba3b879b65010380492fd`, `package.json` declares `"version": "1.1.0"`, whereas MCP `initialize` `serverInfo.version` returns `"1.0.1"`. This is an upstream metadata quirk; `check_dependencies.py --runtime-probe` validates the 14-tool schema directly.
> - **Do NOT assume npm `@ranceowo/serial-agent-mcp@1.1.0` equals commit `69d1933`**: the npm tarball published `2026-04-11` shares version string `1.1.0` but ships only **13 tools** (missing `run_custom_command`). It is classified as `UNVERIFIED_VERSION`.
> - **Hard extension coupling**: the 14-tool `Serial-Agent MCP` (`run_custom_command` -> `POST /api/custom/run`) requires `ranceowo.serialagent-vscode >= 1.2.1`. Older `1.1.0` / `1.1.12` extensions lack `/api/custom/run`.
> - **Do NOT run `npx -y jlink-mcp`**: that fetches upstream `Klievan/jlink-mcp` `v0.8.0` (48 tools), which lacks `gdb_short_halt_experiment`, `exitPolicy`, Windows MI async interrupt, and safe `DEMCR` RMW cleanup.

---

## 4. Upstream Projects & Skills You Do NOT Need to Install

Absence of these items is the **normal, healthy state** (`PASS` / `NOT_INSTALLED_NORMAL`):

| Upstream Project / Skill | Relationship | Install? | Overlap & Risk Notes |
| --- | --- | :---: | --- |
| [`notnameuse/embedded-debug-skill`](https://github.com/notnameuse/embedded-debug-skill) (`001a30c`, MIT) | **Absorbed & adapted** | **No** | Already transformed into `firmware-debug-workflow` and `firmware-debug-gdb`. Installing the original causes duplicate trigger conflicts. |
| Upstream [`Klievan/jlink-mcp`](https://github.com/Klievan/jlink-mcp) (`v0.8.0` / `ad0c023`, MIT) | **Replaced by fork** | **No** | Use the companion fork (`0.8.0-fwdbg.2`, 49 tools). Upstream `v0.8.0` writes `DEMCR = 0` on disarm and uses Windows `SIGINT`. |
| `jlink-mcp/skills/embedded-debugging` | **Bundled in fork, replaced** | **No** | Do **not** enable alongside `firmware-debug-agent`; causes Skill routing conflict. |
| `Rance-OwO/Serial-Agent` `packages/serialagent-skill` (`69d1933`) | **Optional non-required** | **No** | `firmware-debug-workflow` already covers Serial-Agent routing. Upstream `SKILL.md` also lacks YAML frontmatter, so some AI hosts skip it unless locally edited. |
| [`zhinkgit/embeddedskills`](https://github.com/zhinkgit/embeddedskills) (`v0.3.0` / `2544b2d`, MIT) | **Design reference only** | **No** | Overlapping `{workflow, jlink, keil, serial}` conflict with `firmware-debug-agent`. Non-overlapping `{gcc, eide, can, net, terminal, openocd, probe-rs}` are unverified independent user options. |

---

## 5. Verified vs Unverified Versions & Evidence Layers

`scripts/check_dependencies.py` separates three explicit evidence layers and never promotes one layer into another:

- **`A_STATIC`**: Files, version strings, hashes, and local config metadata (default offline mode). Never implies runtime schema or hardware verification.
- **`B_RUNTIME_CONTRACT`**: Opt-in `--runtime-probe` JSON-RPC `initialize` + `notifications/initialized` + `tools/list` check against bundled fixtures. Never implies hardware safety.
- **`C_BEHAVIOR_VERIFICATION`**: Historical automated tests, loopback integration tests, or scoped single-bench hardware verification (`docs/verification-matrix.md`).

**Unverified candidate versions** (reported as `UNVERIFIED_VERSION`, exit code `1`):
- npm `@ranceowo/serial-agent-mcp@1.1.0` (`13` tools, SHA-256 `538F9F65687A86C0EDA7A91CC28A9437826B906616A3287BBE321DB131BE9527`).
- Any `jlink-mcp` build with 49 matching tools whose `serverInfo.version` is not in `["0.8.0-fwdbg.2", "0.8.0-local.2-rc.1"]` (schema equality does **not** prove safe `DEMCR` RMW disarm).
- Any `ranceowo.serialagent-vscode` version newer than `1.2.1` until re-verified.

---

## 6. Impact When Components Are Missing

| Missing Component | Impact | Profile Failure? |
| --- | --- | :---: |
| Python `<3.10` or missing | All `scripts/*.py` offline gates and session locks cannot run | Yes (Standard & Full) |
| Node.js / npm | Cannot build or launch MCP servers | Yes (Standard & Full) |
| `jlink-mcp` fork | No SWD/GDB, SVD, RTT, crash diagnosis, or short-Halt MCP tools | Yes (Standard & Full) |
| SEGGER J-Link pack | `JLinkGDBServerCL` unavailable; no hardware probe connection | Yes (Standard & Full) |
| Arm GNU GDB | `check_symbols.py` returns `MISSING_GDB`; source `Preserve Attach` / `Launch` blocked | Yes (Standard & Full) |
| Keil MDK (`µVision / UV4.exe`) | Only `scripts/keil_build.py` and Serial-Agent Keil bridge actions are unavailable; existing ELF/AXF/BIN/HEX workflows via `J-Link MCP` remain unaffected | **No** (`OPTIONAL / NOT_INSTALLED`, overall `PASS`, exit `0`) |
| VS Code / Serial-Agent MCP / Extension / Bridge | No UART/USB CDC log capture, serial commands, or IDE bridge | Only **Full** (Standard unaffected) |

---

## 7. Running `scripts/check_dependencies.py`

Default mode is **100% offline**, read-only, never modifies configs/env vars, never installs/updates packages, never connects to probes or serial ports, and redacts sensitive fields (including Bridge tokens and Bearer secrets).

### From Source Repository

```powershell
# Standard profile (offline static check, no VS Code required)
python -B scripts/check_dependencies.py --profile standard

# Full profile with JSON output and explicit local paths
python -B scripts/check_dependencies.py --profile full --json --jlink-mcp-path "../jlink-mcp" --serial-agent-mcp-path "<PATH_TO_SERIAL_AGENT>/dist/serial-agent-mcp-1.1.0.js"

# Explicit opt-in Layer B runtime contract probe (trusts ONLY listed local Node.js MCP entries)
python -B scripts/check_dependencies.py --profile standard --runtime-probe --mcp-config "<MCP_CONFIG_JSON>" --trust-mcp-entry jlink-mcp --json
```

### From a Standalone Packaged Skill (No Source Repo Required)

Each Skill built by `scripts/package_skills.py` bundles `scripts/check_dependencies.py`, `config/dependencies.json`, and **only** the 3 compact MCP contract JSONs under `contracts/` (never `tests/`):

```powershell
python -B "<INSTALLED_SKILL_DIR>/scripts/check_dependencies.py" --profile standard --json
```

### Exit Codes & Statuses

| Status | Exit Code | Meaning |
| --- | :---: | --- |
| `PASS` | `0` | Profile requirements satisfied at the checked layer (even when optional `Keil MDK (µVision / UV4.exe)` is `NOT_INSTALLED`) |
| `NOT_INSTALLED` | `0` | Optional project-specific tool not installed (`OPTIONAL / NOT_INSTALLED`); does not downgrade `PASS` |
| `PARTIAL` | `0` | Non-blocking anomaly (e.g., broken configured `--keil-path`, stale Bridge `>24h`, unconfirmed third-party Skill file) |
| `UNVERIFIED_VERSION` | `1` | Component present, but version/variant not verified against baseline (e.g., 13-tool npm `1.1.0`, unknown 49-tool version) |
| `MISSING` / `INCOMPATIBLE` / `CONFLICT` | `2` | Required component missing, incompatible contract/stub/coupling, untrusted command, or confirmed Skill conflict |
| `UNKNOWN` | `3` | Version unreadable, runtime probe timeout, or invalid config input |

---

## 8. Handling Incompatibilities & Skill Conflicts

- **Never rely on auto-downgrade or auto-install**: `check_dependencies.py` only reports issues and official URLs.
- **Wrong `jlink-mcp` (48 tools / `npx`)**: Remove `npx -y jlink-mcp`, clone the companion fork (`0.8.0-fwdbg.2`), run `npm ci && npm run build`, and point MCP config to `node <path>/out/mcp/standalone.js`.
- **Serial-Agent `dist/index.js` stub or 13-tool mismatch**: Check out commit `69d19338ef1eface1efba3b879b65010380492fd`, build `dist/serial-agent-mcp-1.1.0.js`, and install `ranceowo.serialagent-vscode@1.2.1`.
- **Overlapping third-party Skills (`embedded-debugging`, `workflow`, `jlink`, `keil`, `serial`)**: Exclude them via your host's `skills.json` (`include_only` / `exclude`) rather than modifying third-party directories.

---

## 9. Long-Term Dependency Maintenance Rules

1. Every release ships its own pinned `config/dependencies.json` with an explicit `checkedAt` date and matching single-source contract fixtures in `tests/fixtures/`.
2. Upstream updates are reviewed periodically in read-only audits (never auto-merged or auto-upgraded for users).
3. Promote a new upstream version into `recommendedVersion` **only** after:
   - Offline contract and unit tests pass (`check_dependencies.py --runtime-probe` + `unittest`),
   - Any behavioral safety change (e.g., `DEMCR`, `exitPolicy`, `POST /api/custom/run`, `dist/index.js`) is re-verified, and
   - `docs/dependencies.md`, `docs/mcp-compatibility.md`, and `docs/verification-matrix.md` are updated together.
