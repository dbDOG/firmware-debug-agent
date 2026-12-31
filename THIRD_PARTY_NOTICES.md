# Third-Party Notices & Upstream License Preservation

This project (`firmware-debug-agent`) contains original configuration templates,
zero-dependency Python 3 offline validation scripts, synthetic tests, examples, and
documentation, plus **adapted Skill workflows** derived from upstream open-source
work under permissive MIT licenses.

No upstream MCP server source code, unmodified upstream Skill packages, proprietary
vendor binaries, or GPLv3 toolchain executables are redistributed inside this
repository.

---

## 1. `notnameuse/embedded-debug-skill` (Direct Adaptation Source)

- **Repository**: <https://github.com/notnameuse/embedded-debug-skill>
- **Pinned Baseline Commit**: `001a30c677ee473a871af35fe392e494eca4542f`
- **Used In**: Adapted into `skills/firmware-debug-workflow/` (from `embedded-debugging`)
  and `skills/firmware-debug-gdb/` (from `keil-mcp-debug`), plus supporting methodology references.

```text
MIT License

Copyright (c) 2026 notnameuse

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 2. `Rance-OwO/Serial-Agent` (Independent Runtime Dependency & Schema Reference)

- **Repository**: <https://github.com/Rance-OwO/Serial-Agent>
- **Pinned Baseline Commit**: `69d19338ef1eface1efba3b879b65010380492fd`
- **Role**: Independent external `Serial Agent MCP` & `serialagent-skill` referenced at
  runtime by Agent tool schemas (`tests/fixtures/serial_agent_mcp_tools.json`).
  Not modified or redistributed by this repository.

```text
MIT License

Copyright (c) 2026 Rance

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 3. `Klievan/jlink-mcp` (Independent Runtime Dependency & Companion Fork Base)

- **Repository**: <https://github.com/Klievan/jlink-mcp>
- **Pinned Baseline Commit**: `ad0c023946ee5400bf5a87f739bef0595cccef97` (`v0.8.0`)
- **Role**: Independent external `J-Link MCP` (48-tool upstream baseline and companion
  49-tool MIT fork) referenced via contract fixtures (`tests/fixtures/jlink_mcp_tools_v0_8_0.json`
  and `tests/fixtures/jlink_mcp_tools_fork_v0_8_0.json`). Not redistributed inside this repository.

```text
MIT License

Copyright (c) 2026 The Sprk Factory

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 4. `zhinkgit/embeddedskills` (Design Pattern Attribution)

- **Repository**: <https://github.com/zhinkgit/embeddedskills>
- **Referenced Commits**: `5d61e96268f10249b3dc1513aa253df86c8ef263` (`v0.2.0`) / `f18c74767f6f38939b2c31e0bf3ee7385844e568`
- **Role**: Credited for Keil `.uvprojx`/`.uvproj` XML target/artifact discovery and
  `UV4` CLI exit-code/log parsing design patterns in `scripts/discover_project.py` and
  `scripts/keil_build.py`. Not required as a runtime dependency and not redistributed.

```text
MIT License

Copyright (c) 2026 luhao200

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

1. The above copyright notice and this permission notice shall be included in
   all copies or substantial portions of the Software.

2. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
   IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
   FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
   AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
   LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
   SOFTWARE.
```

---

## 5. External Runtime Toolchains (Not Bundled or Redistributed)

The following external tools are invoked purely as separate host executables configured by
the user under their respective licenses and are **never** bundled or distributed by this project:

- **SEGGER J-Link Software and Documentation Pack** (Proprietary SEGGER EULA)
- **Arm Keil MDK (`µVision / UV4.exe` — optional, MDK 5 CLI binary; Keil 4 not required) & CMSIS-SVD Device Family Packs** (Proprietary / vendor licenses)
- **Arm GNU Toolchain / GNU GDB (`arm-none-eabi-gdb`)** (GNU GPLv3)
