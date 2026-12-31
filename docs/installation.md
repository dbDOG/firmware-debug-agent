# Installation Guide

This guide covers installing external host dependencies, building the companion **`jlink-mcp` fork (`0.8.0-fwdbg.2`)** from source in a sibling workspace directory, installing `firmware-debug-agent` Skills, and configuring your AI host.

> **Source-Only Dual-Repository Release** — Neither npm packages nor prebuilt binaries are distributed for this release. Do **not** use `npx -y jlink-mcp` as the install method for the companion fork; that command downloads upstream `Klievan/jlink-mcp` (`v0.8.0`, 48 tools).

Recommended sibling layout:

```text
workspace/
├── firmware-debug-agent/   # Main repo (1.0.0)
└── jlink-mcp/              # Companion fork (0.8.0-fwdbg.2)
```

## Choose Your Profile: Standard vs Full

See [dependencies.md](dependencies.md) for the complete version baseline, official download URLs, and unneeded upstream Skills:
- **Standard** (no VS Code or Keil required): `firmware-debug-agent` + both Skills + `jlink-mcp` fork (`0.8.0-fwdbg.2`, 49 tools) + Python 3.10+ + Node.js 18+/npm + SEGGER J-Link + Arm GNU GDB (`Keil MDK (µVision / UV4.exe)` is strictly optional).
- **Full** (no Keil required): Standard + VS Code (`>=1.85.0`) + `Serial-Agent MCP` (commit `69d19338ef1eface1efba3b879b65010380492fd`, 14 tools, entrypoint **`dist/serial-agent-mcp-1.1.0.js`** — do **not** use the broken `dist/index.js` stub) + `ranceowo.serialagent-vscode@1.2.1` + Bridge.

Run the offline compatibility check at any time:

```powershell
python -B scripts/check_dependencies.py --profile standard --json
```

## 1. Prerequisites (External Host Dependencies)

`firmware-debug-agent` itself uses **Python 3.10+** standard library only (zero `pip` packages). Install external runtime tools separately from their official sources:

| Component | Required For | Notes |
| --- | --- | --- |
| **Python 3.10+** | All `scripts/*.py` offline gates | Standard library only |
| **Node.js 18+ & npm** | Building & running `jlink-mcp` fork | Needed for `npm ci && npm run build` and `node out/mcp/standalone.js` (network needed for `npm ci`) |
| **J-Link MCP Fork (`0.8.0-fwdbg.2`)** | SWD/GDB, crash diagnosis, SVD, RTT, short-Halt | Companion source-only MIT fork (49 tools). Build from source (Section 3) |
| **Serial Agent MCP** | Full profile only: UART/USB CDC logs, commands, optional Keil bridge | Upstream `Rance-OwO/Serial-Agent` commit `69d1933` (14 tools, `dist/serial-agent-mcp-1.1.0.js`) + `ranceowo.serialagent-vscode@1.2.1` |
| **SEGGER J-Link Software Pack** | J-Link probe & `JLinkGDBServerCL` | Proprietary vendor package; configure `tools.jlinkInstallDir` |
| **Arm GNU Toolchain (`arm-none-eabi-gdb`)** | Source-level GDB & DWARF line checks | GPLv3 external binary; configure `tools.gdbPath` |
| **Keil MDK (µVision / UV4.exe)** | Strictly optional; only for Keil `.uvprojx`/`.uvproj` build/flash | Proprietary toolchain (`UV4.exe` is Keil MDK 5's CLI binary, not legacy Keil 4); configure `tools.keilPath` |

Never copy proprietary vendor executables, SVD packs, or GPLv3 toolchains into either repository.

## 2. Initialize Runtime Storage (`FIRMWARE_DEBUG_HOME`)

Keep station configs, session audit logs, and temporary files **outside** your firmware Git repository. Run from `workspace/firmware-debug-agent/`:

**Windows PowerShell:**

```powershell
# 1. Preview planned directories and auto-discovered tools (zero writes)
python -B scripts/init_environment.py --data-home "$env:USERPROFILE\.firmware-debug" --dry-run --json

# 2. Initialize stations/, sessions/, logs/, tmp/ and a draft station JSON (idempotent)
python -B scripts/init_environment.py --data-home "$env:USERPROFILE\.firmware-debug" --json

# 3. Read-only health check
python -B scripts/init_environment.py --data-home "$env:USERPROFILE\.firmware-debug" --check --json
```

**macOS / Linux (Bash):**

```bash
python3 -B scripts/init_environment.py --data-home "$HOME/.firmware-debug" --dry-run --json
python3 -B scripts/init_environment.py --data-home "$HOME/.firmware-debug" --json
python3 -B scripts/init_environment.py --data-home "$HOME/.firmware-debug" --check --json
```

`FIRMWARE_DEBUG_HOME` resolution priority:
1. Explicit `--data-home` CLI argument
2. Environment variable `FIRMWARE_DEBUG_HOME`
3. Workspace `.agents/firmware-debug-env.json` (lookup stops at `.git`)
4. Default `<USER_HOME>/.firmware-debug`

## 3. Build & Verify the Companion `jlink-mcp` Fork (`0.8.0-fwdbg.2`)

From `workspace/` (or `cd ../jlink-mcp` if currently in `workspace/firmware-debug-agent/`):

```powershell
# 1. Clone the companion fork as a sibling repo (network required; planned GitHub URL)
git clone https://github.com/dbDOG/jlink-mcp.git
cd jlink-mcp

# 2. Install locked dependencies (network required) and compile TypeScript -> out/mcp/standalone.js
npm ci
npm run build
```

### Verify `initialize` Version & 49-Tool Contract

Run from `workspace/jlink-mcp/`. Sends `initialize`, sends `notifications/initialized`, requests `tools/list`, enforces a 10-second timeout, and exits `0` **only** when `version === "0.8.0-fwdbg.2"`, `toolCount === 49`, and `gdb_short_halt_experiment` exists.

**Windows PowerShell (5.1 / 7+):**

```powershell
@'
const { spawn } = require("child_process");
const p = spawn(process.execPath, ["out/mcp/standalone.js"], { stdio: ["pipe", "pipe", "pipe"] });
const timer = setTimeout(() => { console.error("FAIL: timeout after 10s"); p.kill(); process.exit(1); }, 10000);
let buf = "", stderr = "", version = null;
p.stderr.on("data", (d) => { stderr += d.toString(); });
p.on("error", (err) => { clearTimeout(timer); console.error("FAIL: spawn error:", err.message); process.exit(1); });
p.on("exit", (code) => { if (code !== 0 && code !== null) { clearTimeout(timer); console.error("FAIL: server exited with code", code, stderr); process.exit(1); } });
p.stdout.on("data", (d) => {
  buf += d.toString();
  const lines = buf.split(/\r?\n/);
  buf = lines.pop();
  for (const line of lines) {
    if (!line.trim()) continue;
    let msg;
    try { msg = JSON.parse(line); } catch { continue; }
    if (msg.id === 1 && msg.result) {
      version = msg.result.serverInfo && msg.result.serverInfo.version;
      p.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
      p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} }) + "\n");
    } else if (msg.id === 2 && msg.result) {
      clearTimeout(timer);
      const names = (msg.result.tools || []).map((t) => t.name);
      const ok = version === "0.8.0-fwdbg.2" && names.length === 49 && names.includes("gdb_short_halt_experiment");
      console.log(JSON.stringify({ ok, version, toolCount: names.length, hasShortHalt: names.includes("gdb_short_halt_experiment") }));
      p.kill();
      process.exit(ok ? 0 : 1);
    }
  }
});
p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "verify", version: "1.0.0" } } }) + "\n");
'@ | node -
```

**macOS / Linux (Bash):**

```bash
node - << 'EOF'
const { spawn } = require("child_process");
const p = spawn(process.execPath, ["out/mcp/standalone.js"], { stdio: ["pipe", "pipe", "pipe"] });
const timer = setTimeout(() => { console.error("FAIL: timeout after 10s"); p.kill(); process.exit(1); }, 10000);
let buf = "", stderr = "", version = null;
p.stderr.on("data", (d) => { stderr += d.toString(); });
p.on("error", (err) => { clearTimeout(timer); console.error("FAIL: spawn error:", err.message); process.exit(1); });
p.on("exit", (code) => { if (code !== 0 && code !== null) { clearTimeout(timer); console.error("FAIL: server exited with code", code, stderr); process.exit(1); } });
p.stdout.on("data", (d) => {
  buf += d.toString();
  const lines = buf.split(/\r?\n/);
  buf = lines.pop();
  for (const line of lines) {
    if (!line.trim()) continue;
    let msg;
    try { msg = JSON.parse(line); } catch { continue; }
    if (msg.id === 1 && msg.result) {
      version = msg.result.serverInfo && msg.result.serverInfo.version;
      p.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
      p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} }) + "\n");
    } else if (msg.id === 2 && msg.result) {
      clearTimeout(timer);
      const names = (msg.result.tools || []).map((t) => t.name);
      const ok = version === "0.8.0-fwdbg.2" && names.length === 49 && names.includes("gdb_short_halt_experiment");
      console.log(JSON.stringify({ ok, version, toolCount: names.length, hasShortHalt: names.includes("gdb_short_halt_experiment") }));
      p.kill();
      process.exit(ok ? 0 : 1);
    }
  }
});
p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "verify", version: "1.0.0" } } }) + "\n");
EOF
```

Expected output: `{"ok":true,"version":"0.8.0-fwdbg.2","toolCount":49,"hasShortHalt":true}` with exit code `0`.

## 4. Package & Install `firmware-debug-agent` Skills

Return to `workspace/firmware-debug-agent/` (e.g., `cd ../firmware-debug-agent` from `workspace/jlink-mcp/`). Single-line commands compatible with PowerShell and Bash:

```powershell
# Build standalone ordinary-file packages into dist/skills/ (default version: 1.0.0)
python -B scripts/package_skills.py build-package --out dist/skills --json

# Verify SHA-256 manifest, Python syntax, and ordinary-file hygiene
python -B scripts/package_skills.py verify --dest dist/skills --json

# Install to your AI host's Skill directory
python -B scripts/package_skills.py install --source dist/skills --dest "<YOUR_AGENT_SKILLS_DIR>" --json

# Protected update (preserves user edits unless --force with backup)
python -B scripts/package_skills.py update --source dist/skills --dest "<YOUR_AGENT_SKILLS_DIR>" --json
```

For workspace-scoped discovery in hosts that read `.agents/skills.json`, point `entries` directly at `skills/`.

> **Avoid Skill Routing Conflicts**: The `jlink-mcp` repository ships its own `skills/embedded-debugging/SKILL.md`. When using `firmware-debug-agent`, register **only** the `jlink-mcp` MCP server—do **not** also install or enable `jlink-mcp`'s bundled `embedded-debugging` Skill.

## 5. Register Both Independent MCP Servers

Add both servers to your AI host's MCP configuration file (Claude Code, Cursor, Antigravity, Codex, etc.), replacing the placeholders with your actual local paths (use forward slashes `/` or escaped `\\` in JSON on Windows):

```json
{
  "mcpServers": {
    "jlink-mcp": {
      "command": "node",
      "args": ["<PATH_TO_WORKSPACE>/jlink-mcp/out/mcp/standalone.js"],
      "env": {
        "JLINK_INSTALL_DIR": "<SEGGER_JLINK_DIR>",
        "GDB_PATH": "<ARM_GNU_TOOLCHAIN_DIR>/bin/arm-none-eabi-gdb.exe",
        "JLINK_INTERFACE": "SWD",
        "JLINK_SPEED": "1000"
      }
    },
    "serial-agent": {
      "command": "node",
      "args": ["<PATH_TO_SERIAL_AGENT>/dist/serial-agent-mcp-1.1.0.js"]
    }
  }
}
```

Notes:
- Leave `JLINK_DEVICE` unset if you work across multiple boards and configure targets per project via `debug/project.json` or `set_device`.
- Use a conservative `JLINK_SPEED` (`100`–`1000` kHz) during initial bringup.
- For `Serial Agent MCP` (Full profile only), launch `dist/serial-agent-mcp-1.1.0.js` (never `dist/index.js`) and ensure `ranceowo.serialagent-vscode@1.2.1` is active in VS Code (`>=1.85.0`). See [dependencies.md](dependencies.md) for npm `1.1.0` 13-tool vs 14-tool caveats.
- On Linux/macOS, drop `.exe` from `GDB_PATH` (e.g., `/usr/bin/arm-none-eabi-gdb`).

## 6. Uninstalling

Removing `firmware-debug-agent` and `jlink-mcp` does **not** uninstall or alter your system toolchains (Python, Node.js, SEGGER J-Link, Arm GNU GDB, Keil MDK, or VS Code):

1. Remove the `jlink-mcp` (and optionally `serial-agent`) entries from your AI host's MCP configuration file.
2. Delete the installed `firmware-debug-workflow/` and `firmware-debug-gdb/` directories from your AI host's Skill directory (or remove the entry from `.agents/skills.json` if using workspace-scoped discovery).
3. Delete the cloned `workspace/firmware-debug-agent/` and `workspace/jlink-mcp/` directories.
4. *(Optional)* Remove `<FIRMWARE_DEBUG_HOME>` (default `<USER_HOME>/.firmware-debug`) only after archiving any session records or station configs you still need.
