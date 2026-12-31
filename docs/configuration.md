# Configuration Reference

`firmware-debug-agent` keeps configuration strictly separated into three JSON schemas (`schemaVersion: 2`). Templates live in [config/](../config/).

## 1. Project Config (`debug/project.json` or `debug/targets/<profile>.json`)

Safe to commit into your firmware Git repository. Never put probe serial numbers, COM ports, or machine-specific drive paths here.

| Field | Required | Description |
| --- | --- | --- |
| `schemaVersion` | Yes | Must be `2` |
| `projectId` | Yes | Logical project identifier (letters, digits, `-`, `_`, or safe Unicode labels) |
| `target.device` | Yes | Exact J-Link device name (e.g., `STM32F407VG`, `nRF52840_XXAA`) |
| `target.architecture` | Yes | Target core (e.g., `cortex-m4`, `cortex-m33`) |
| `target.svdPath` | Optional | Relative path to CMSIS-SVD file for named peripheral decoding |
| `build.system` | Yes | Build system identifier (`keil`, `cmake`, `gcc`, `make`, `eide`, `external`, `prebuilt`, etc.) |
| `build.projectFile` | Optional | Relative path to `.uvprojx`/`.uvproj` (Keil) or external project file (e.g., `CMakeLists.txt`, `Makefile`, `.eide/eide.yml`) |
| `build.targetName` | Optional | Build/target name (mandatory for Keil XML target binding) |
| `build.imageRole` | Yes | `app` or `bootloader` (Bootloader profiles should keep `defaultFlashAllowed: false`) |
| `build.symbolFile` | Yes | Relative path to `.axf`/`.elf` (for `build.system="keil"`, must match Keil `<OutputDirectory>` / `<OutputName>`) |
| `build.flashArtifact` | Optional | Relative path to `.hex`/`.bin` flash image |
| `flash.owner` | Yes | Single designated flash owner (`jlink-mcp` or `serial-agent-keil`) |
| `flash.allowedRanges` | Yes | Array of `{ name, start, size }` hex regions permitted for writes |
| `flash.protectedRanges` | Yes | Array of `{ name, start, size }` regions strictly forbidden (e.g., Bootloader, calibration data) |
| `flash.requireVerify` | Yes | Boolean; keeps post-flash readback verification mandatory |
| `evidence.channels` | Optional | Enabled channels (`["uart", "rtt", "gdb"]`) |
| `evidence.prefer` | Optional | Preferred passive-first order (e.g., `["uart", "rtt"]`) |
| `debug.defaultIntent` | Yes | `preserve-attach` (safest default), `probe-test`, or `launch` |
| `debug.allowAutoReset` | Yes | Boolean; keep `false` unless explicitly desired |
| `debug.haltSafetyPolicy` | Yes | e.g., `confirm-before-halt` |
| `debug.exitPolicy` | Yes | `leave-halted` or `leave-running` (`reset` remains deferred on hardware) |
| `debug.entrySymbol` | Optional | Default entry symbol for `Launch` sessions (e.g., `main`) |

### Multi-Variant Boards (`debug/targets/*.json`)

If your repository builds multiple hardware revisions or roles (e.g., `rev-a-app.json`, `rev-a-boot.json`, `rev-b-app.json`), all helper scripts **require explicit selection** and refuse silent fallback (`AMBIGUOUS_TARGET_PROFILE`). Pass `--project` or `--project-config` on JSON-config scripts; for `discover_project.py` and `keil_build.py`, use `--project` for `.uvprojx` and `--project-config` for the profile JSON.

## 2. Station Config (`<FIRMWARE_DEBUG_HOME>/stations/<station>.json`)

**Machine-private. Never commit to Git.** Describes one physical desk/bench setup:

| Field | Description |
| --- | --- |
| `stationId` | Unique desk/bench identifier |
| `probe.provider` | `jlink` (current reference backend) |
| `probe.interface` | `SWD` or `JTAG` |
| `probe.speedKHz` | Clock rate in kHz (`100`–`1000` recommended for bringup) |
| `probe.selection` | `auto-if-single` or explicit serial selection |
| `probe.serialNumber` | Optional probe serial number (required when multiple probes are attached) |
| `uart.port` | Serial port identifier (or `COM_UNSET` before binding) |
| `uart.baudRate` | Default UART baud rate (e.g., `115200`) |
| `uart.usbIdentity` | Optional `{ vid, pid, serial, pnpDeviceId }` to prevent binding the wrong COM port |
| `tools.keilPath` | Optional path to `Keil MDK (µVision / UV4.exe)` (`UV4.exe` is the Keil MDK 5 CLI binary; Keil 4 is not required) |
| `tools.jlinkInstallDir` | Local SEGGER J-Link installation directory |
| `tools.gdbPath` | Local `arm-none-eabi-gdb` executable path |
| `gdbServer` | `{ host, port, rttTelnetPort, swoPort }` (defaults: `localhost`, `2331`, `19021`, `2332`) |
| `preflight` | `{ requireOfficialProbe, requireSerialNumber, allowUnknownHardwareVersion }` |

## 3. Session Record (`<FIRMWARE_DEBUG_HOME>/sessions/<run-id>.json`)

Managed automatically by `scripts/session_record.py` under OS file locking. Tracks:
- `boardBinding`: Probe identity, UART identity verification, and `confirmedForWrite` flag.
- `build`: Exact `targetName`, `symbolFile`, `symbolSha256`, `flashArtifact`, and `flashArtifactSha256`.
- `operations`: `flashOwner`, `flashVerification`, `gdbIntent`, `probeOwner`, `gdbConnected`, `breakpointsCreated`, and `status`.
- `final`: `mcuState` (`unknown` when unobserved), `exitPolicyApplied`, `probeReleased`, `breakpointsCleared`, and `regression`.

Validate any combination offline with:

```bash
python -B scripts/validate_configs.py \
  --project "<PROJECT_OR_PROFILE_JSON>" \
  --station "<STATION_JSON>" \
  --session "<OPTIONAL_SESSION_JSON>" --json
```
