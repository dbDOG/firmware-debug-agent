# Security & Hardware Safety Policy

## 1. Scope of Safety Boundaries

`firmware-debug-agent` orchestrates AI coding agents over embedded hardware debugging tools (`J-Link MCP` and `Serial Agent MCP`). Because embedded systems can drive physical actuators, power converters, heaters, and non-volatile Flash/Bootloader partitions, users MUST understand these enforcement limits:

1. **Skill Text Is Not a Hardware Lock**:
   - Instructions in `SKILL.md` guide Agent reasoning and invoke offline validation scripts, but cannot physically block an Agent running in unrestricted auto-approve mode from calling direct MCP tools (`flash`, `erase`, `write_memory`, `reset`, `halt`).
   - Always pair workflow scripts with host OS workspace sandboxing, tool approval prompts, and physical hardware interlocks.
2. **Physical Safety Before Halt / Reset / Flash**:
   - Halting a microcontroller freezes PWM outputs, watchdog feeders, and control loops. Always physically isolate hazardous loads (motors, heaters, high-voltage power stages) before attaching a debugger.
3. **No Secrets or Machine-Private Configs in Git**:
   - Never commit real station files (`stations/*.json`), session logs, probe serial numbers, bridge auth tokens, or proprietary firmware artifacts (`.axf`, `.elf`, `.hex`, `.bin`, `.map`) to public repositories.
   - Keep private runtime state isolated under `FIRMWARE_DEBUG_HOME` outside the project repository.

## 2. Reporting Security or Safety Defects

If you discover a path-confinement bypass, Flash range validation defect, accidental reset/erase path, or credential handling bug in `scripts/` or `skills/`:

- **General bugs & feature requests**: Open an issue on [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues).
- **Security or hardware-safety vulnerabilities**: Check whether GitHub's private reporting option is available under the repository's **Security** tab (`https://github.com/dbDOG/firmware-debug-agent/security`). If private reporting is not enabled yet, open a minimal, sanitized [GitHub Issue](https://github.com/dbDOG/firmware-debug-agent/issues) describing the affected component without posting exploit details or sensitive hardware data so maintainers can coordinate remediation.
- Do **not** include proprietary firmware binaries, real hardware schematics, bridge tokens, or live probe/device serial numbers in public issue reports.
