# Quick Start

This guide uses a **sibling workspace layout** so commands can be copied in order without nested clones or missing paths:

```text
workspace/
├── firmware-debug-agent/   # Main repo (1.0.0)
└── jlink-mcp/              # Companion fork (0.8.0-fwdbg.2)
```

> **Offline vs. Network Steps**: Step 1 (`git clone`) and Step 6 (`npm ci`) require network access. Steps 2–5 and Step 8 run **without physical hardware**; Steps 2–4 run purely offline once source is on disk.

---

## Step 1: Clone Both Repositories as Siblings (Network Required)

Run from your chosen **parent directory** (e.g., `<YOUR_DEV_DIR>` or `~/dev`; works in PowerShell and Bash):

```powershell
mkdir workspace
cd workspace
git clone --branch v1.0.0 https://github.com/dbDOG/firmware-debug-agent.git
git clone --branch v0.8.0-fwdbg.2 https://github.com/dbDOG/jlink-mcp.git
```

## Step 2: Pre-Install Environment & Config Check (No Hardware)

Prerequisite: **Python 3.10+** (standard library only; zero `pip` packages). From `workspace/`:

```powershell
cd firmware-debug-agent

# 1. Pre-install dependency check (Standard profile; see docs/dependencies.md for Full)
#    Note: jlink-mcp reports MISSING until Step 6 builds it — this is expected before build.
python -B scripts/check_dependencies.py --profile standard

# 2. Preview private runtime storage (zero disk writes)
#    PowerShell:
python -B scripts/init_environment.py --data-home "$env:USERPROFILE\.firmware-debug" --dry-run --json
#    Bash (macOS / Linux):
#    python3 -B scripts/init_environment.py --data-home "$HOME/.firmware-debug" --dry-run --json

# 3. Validate synthetic Cortex-M4 example configs
python -B scripts/validate_configs.py --project "examples/generic-cm4-demo/debug/targets/rev-a-app.json" --station "examples/generic-cm4-demo/station.demo.json" --json
```

> **Optional (for contributors)**: You can also run the developer offline test suite (`python -B -m unittest discover -s tests -q`), though end users do not need to run unit tests to complete installation.

## Step 3: Package Both Skills (Offline)

Still inside `workspace/firmware-debug-agent/`:

```powershell
python -B scripts/package_skills.py build-package --out dist/skills --json
python -B scripts/package_skills.py verify --dest dist/skills --json
```

Confirm `"version": "1.0.0"` and `"status": "OK"` for both `firmware-debug-workflow` and `firmware-debug-gdb`.

## Step 4: Install Skills Into Your Target AI Host (Offline)

Still inside `workspace/firmware-debug-agent/`, install the verified ordinary-file packages into your AI host's Skill directory (replace `<YOUR_AGENT_SKILLS_DIR>` with your host path, e.g., `$env:USERPROFILE\.claude\skills` or your workspace `.agents/skills` directory):

```powershell
python -B scripts/package_skills.py install --source dist/skills --dest "<YOUR_AGENT_SKILLS_DIR>" --json
python -B scripts/package_skills.py verify --dest "<YOUR_AGENT_SKILLS_DIR>" --json
```

## Step 5: Verify AI Host Skill Discovery

Restart or refresh your AI coding host and verify it sees **both** Skills:
- `firmware-debug-workflow`
- `firmware-debug-gdb`

Quick check prompt (zero hardware):
> *"List the available firmware-debug Skills you have loaded and summarize when each one applies. Do not call any MCP tools or touch hardware."*

Expected result: the host names both peer Skills and distinguishes general triage/closed-loop workflow (`firmware-debug-workflow`) from explicit source-level GDB sessions (`firmware-debug-gdb`).

---

## Step 6: Build & Register the Companion `jlink-mcp` Fork (Full Hardware Environment)

Prerequisite: **Node.js 18+** and **npm** (network required for `npm ci`).

> **Do not install the fork with `npx -y jlink-mcp`.** That pulls upstream `Klievan/jlink-mcp` (`v0.8.0`, 48 tools) rather than this fork (`0.8.0-fwdbg.2`, 49 tools).

From `workspace/firmware-debug-agent/`, switch to the sibling `jlink-mcp` directory:

```powershell
cd ../jlink-mcp
npm ci
npm run build
```

Register `out/mcp/standalone.js` (and optionally `Serial Agent MCP`) in your AI host's MCP config—see [installation.md](installation.md) for copy-paste JSON templates.

> **Avoid Skill Routing Conflicts**: Register **only** the `jlink-mcp` MCP server. Do **not** simultaneously enable `jlink-mcp/skills/embedded-debugging` alongside `firmware-debug-agent`.

## Step 7: Verify MCP `initialize` Version & 49-Tool Contract

Run from `workspace/jlink-mcp/`. This check sends `initialize`, sends `notifications/initialized`, queries `tools/list`, enforces a 10-second timeout, and exits with code `0` **only** if version is `0.8.0-fwdbg.2`, tool count is `49`, and `gdb_short_halt_experiment` is present.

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

**macOS / Linux (Bash):** Replace `@'` / `'@ | node -` with `node - << 'EOF'` and `EOF` (see [installation.md](installation.md) for the exact Bash block).

## Step 8: First Zero-Hardware Natural-Language Prompt

Return to `workspace/firmware-debug-agent/` (or open it in your AI host) and try a safe, zero-hardware `L1` prompt first:

> *"Read `examples/generic-cm4-demo/debug/targets/rev-a-app.json` and `examples/generic-cm4-demo/station.demo.json`, run the offline config validator, and summarize the allowed Flash ranges, protected Bootloader range, and exit policy. Do not connect to hardware."*

## Next Step: Connect Your Own MCU Project

Once ready for hardware bringup, initialize your private `FIRMWARE_DEBUG_HOME` (`scripts/init_environment.py`), create `debug/project.json` (or `debug/targets/<profile>.json`), and follow [dependencies.md](dependencies.md), [installation.md](installation.md), [configuration.md](configuration.md), [examples.md](examples.md), and [safety.md](safety.md).
