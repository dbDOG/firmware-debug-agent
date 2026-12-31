# Acknowledgements

`firmware-debug-agent` builds on the ideas, protocols, and open-source tools created by the embedded AI tooling community.

We gratefully acknowledge the authors and maintainers of the following MIT-licensed projects:

- **[notnameuse/embedded-debug-skill](https://github.com/notnameuse/embedded-debug-skill)** (`MIT`, Copyright (c) 2026 notnameuse) — Direct adaptation source for the embedded debugging methodology and GDB workflow structure adapted into `skills/firmware-debug-workflow/` and `skills/firmware-debug-gdb/`.
- **[Klievan/jlink-mcp](https://github.com/Klievan/jlink-mcp)** (`MIT`, Copyright (c) 2026 The Sprk Factory) — Upstream baseline (`v0.8.0`, 48 tools) for the companion `jlink-mcp` fork (`0.8.0-fwdbg.2`, 49 tools) and runtime probe/GDB/SVD/RTT foundation.
- **[Rance-OwO/Serial-Agent](https://github.com/Rance-OwO/Serial-Agent)** (`MIT`, Copyright (c) 2026 Rance) — Independent external MCP server and IDE bridge providing UART/USB CDC diagnostics and supported Keil build/flash workflows.
- **[zhinkgit/embeddedskills](https://github.com/zhinkgit/embeddedskills)** (`MIT`, Copyright (c) 2026 luhao200) — Design inspiration for Keil `.uvprojx`/`.uvproj` XML target/artifact discovery and `UV4` CLI exit-code/log parsing patterns re-implemented in `scripts/discover_project.py` and `scripts/keil_build.py`.

For the exact attribution breakdown (direct adaptation vs. fork vs. external dependency vs. design inspiration vs. original work), see [docs/project-origins.md](docs/project-origins.md). For full verbatim license texts and external toolchain notices, see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
