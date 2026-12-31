## Summary
Briefly describe the change and why it is needed.

## Architecture & Scope Checklist
- [ ] Preserves the two-independent-MCP architecture (no relay/gateway MCP added).
- [ ] Keeps `firmware-debug-workflow` and `firmware-debug-gdb` as independent peer Skills.
- [ ] No hardcoded MCU models, COM ports, probe serial numbers, or machine-private paths.
- [ ] No third-party MCP source or proprietary vendor binaries added.

## Verification Status (Check Accurate Tags)
- [ ] `[Offline Verified]` Ran `python -B -m unittest discover -s tests -v`
- [ ] `[Offline Verified]` Validated example configs (`scripts/validate_configs.py`)
- [ ] `[Offline Verified]` Verified Skill packaging (`scripts/package_skills.py`)
- [ ] `[Reference Bench Verified]` Tested on physical hardware (describe exact scope below)
- [ ] `[Not Hardware Verified]` Hardware behavior not tested on a real board

## Privacy Check
- [ ] No real serial numbers, internal stage IDs, company names, or private logs included.
