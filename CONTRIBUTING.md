# Contributing to Firmware Debug Agent

Thank you for your interest in contributing to `firmware-debug-agent`.

## Development Principles

1. **Maintain Architecture Boundaries**:
   - Do not add a relay/gateway MCP between `Serial Agent MCP` and `J-Link MCP`.
   - Keep `firmware-debug-workflow` and `firmware-debug-gdb` as independent peer Skills.
   - Do not copy third-party MCP source code or proprietary vendor toolchains (SEGGER, Keil, SVD, GNU GDB binaries) into this repository.
2. **Keep Skills & Scripts Vendor-Neutral**:
   - Never hardcode specific MCU models, COM ports, probe serial numbers, machine-specific drive paths, or private workspace folders into `skills/`, `scripts/`, `config/`, or `tests/`.
   - Use synthetic placeholder data in all tests and examples.
3. **Preserve Honest Verification Boundaries**:
   - Never mark hardware-dependent behavior as verified based solely on offline unit tests or mocks.
   - Clearly distinguish `[离线验证通过]` from `[未真机验证]` in pull requests and documentation.

## Required Offline Checks Before Submitting a PR

Run all offline checks from the repository root (Python 3.10+):

```bash
# 1. Full offline unit test suite
python -B -m unittest discover -s tests -v

# 2. Validate example configurations
python -B scripts/validate_configs.py \
  --project "config/project.example.json" \
  --station "config/station.example.json" \
  --session "config/session-record.example.json" --json

# 3. Verify ordinary-file Skill packaging hygiene
python -B scripts/package_skills.py build-package --out dist/skills --json
python -B scripts/package_skills.py verify --dest dist/skills --json
```

## License & Attribution

- By submitting contributions (via pull requests or [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues)), ensure you have the right to license your changes under the project's [MIT License](LICENSE) (`Copyright (c) 2026 dbDOG`).
- Use [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues) for general collaboration, and follow [SECURITY.md](SECURITY.md) for security or hardware-safety defects.
- Preserve all upstream copyright notices in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
