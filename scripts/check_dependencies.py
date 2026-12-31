#!/usr/bin/env python3
"""Offline-first Standard / Full dependency and MCP contract compatibility checker.

Pure Python 3.10+ standard library. Never downloads, installs, updates, or deletes
components, never edits user configuration or environment variables, and never
touches physical debug probes, serial ports, or real GDB servers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.dont_write_bytecode = True
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from firmware_debug_paths import configure_utf8_stdio, load_json_file, resolve_data_home
except ImportError:  # pragma: no cover - fallback if invoked standalone without helper
    def configure_utf8_stdio() -> None:
        for stream_name in ("stdout", "stderr"):
            stream = getattr(sys, stream_name, None)
            if stream is not None and hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(encoding="utf-8", errors="replace")
                except OSError:
                    pass

    def load_json_file(path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8"))

    def resolve_data_home(*, explicit: str | None = None, workspace: Path | None = None) -> tuple[Path, str]:
        if explicit:
            return Path(explicit).expanduser().resolve(strict=False), "explicit"
        env_val = os.environ.get("FIRMWARE_DEBUG_HOME")
        if env_val:
            return Path(env_val).expanduser().resolve(strict=False), "env"
        return (Path.home() / ".firmware-debug").resolve(strict=False), "default"


EXIT_CODES: dict[str, int] = {
    "PASS": 0,
    "PARTIAL": 0,
    "NOT_INSTALLED": 0,
    "UNVERIFIED_VERSION": 1,
    "MISSING": 2,
    "INCOMPATIBLE": 2,
    "CONFLICT": 2,
    "UNKNOWN": 3,
}

BLOCKED_LAUNCH_BINARIES: frozenset[str] = frozenset({
    "npx",
    "npx.cmd",
    "npx.ps1",
    "npm",
    "npm.cmd",
    "npm.ps1",
    "cmd",
    "cmd.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "sh",
    "bash",
    "zsh",
    "dash",
    "curl",
    "curl.exe",
    "wget",
    "pip",
    "pip3",
    "uvx",
})

ALLOWED_JS_EXTS: frozenset[str] = frozenset({".js", ".mjs", ".cjs"})
ALLOWED_NODE_BASENAMES: frozenset[str] = frozenset({"node", "node.exe"})
ALLOWED_PYTHON_BASENAMES: frozenset[str] = frozenset({"python", "python3", "python.exe", "python3.exe"})
MAX_PROBE_SERVERS = 2
MAX_PROBE_BUFFER_BYTES = 512 * 1024
STUB_MAX_BYTES = 256

SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|apikey|api_key|authorization|credential)",
    re.IGNORECASE,
)
BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)
VERSION_TUPLE_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")

DEFAULT_OVERLAPPING_SKILLS: tuple[str, ...] = ("embedded-debugging", "workflow", "jlink", "keil", "serial")
DEFAULT_OPTIONAL_SERIAL_SKILLS: tuple[str, ...] = ("serialagent", "serialagent-skill", "serial-agent")
DEFAULT_NON_OVERLAPPING_SKILLS: tuple[str, ...] = ("gcc", "eide", "can", "net", "terminal", "openocd", "probe-rs")
SELF_SKILL_NAMES: frozenset[str] = frozenset({"firmware-debug-workflow", "firmware-debug-gdb"})


def _redact_string(text: str, extra_secrets: Sequence[str] = ()) -> str:
    masked = BEARER_RE.sub(r"\1[REDACTED]", text)
    for secret in extra_secrets:
        if secret and len(secret) >= 4 and secret in masked:
            masked = masked.replace(secret, "[REDACTED]")
    return masked


def _redact_obj(obj: Any, extra_secrets: Sequence[str] = ()) -> Any:
    """Recursively mask sensitive keys, bearer tokens, and collected secret values."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if SECRET_KEY_RE.search(key_str) and not key_str.lower().endswith(("present", "redacted")):
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = _redact_obj(v, extra_secrets)
        return cleaned
    if isinstance(obj, list):
        return [_redact_obj(item, extra_secrets) for item in obj]
    if isinstance(obj, str):
        return _redact_string(obj, extra_secrets)
    return obj


def _parse_version_tuple(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    match = VERSION_TUPLE_RE.search(raw)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def _sha256_lf_file(path: Path) -> str:
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest().upper()


def _default_manifest_path() -> Path:
    return SCRIPT_DIR.parent / "config" / "dependencies.json"


def load_manifest(manifest_path: Path | None = None) -> tuple[dict[str, Any], Path]:
    path = (manifest_path or _default_manifest_path()).expanduser().resolve(strict=False)
    if not path.is_file():
        raise FileNotFoundError(f"Dependency manifest not found: {path.as_posix()}")
    data = load_json_file(path)
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ValueError(f"Unsupported dependency manifest schema in {path.as_posix()}")
    return data, path


def resolve_contract_fixture(rel_fixture: str, manifest_path: Path) -> Path | None:
    """Resolve MCP contract fixture cleanly from packaged Skill contracts/ or repo tests/fixtures/."""
    basename = Path(rel_fixture).name
    candidates = [
        SCRIPT_DIR.parent / "contracts" / basename,
        manifest_path.parent.parent / rel_fixture,
        SCRIPT_DIR.parent / rel_fixture,
        SCRIPT_DIR.parent / "tests" / "fixtures" / basename,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand.resolve(strict=False)
    return None


def _run_version_cmd(executable: Path, args: Sequence[str], timeout: float = 3.0) -> str | None:
    """Run a read-only --version invocation without shell=True."""
    try:
        proc = subprocess.run(
            [str(executable), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if not combined:
        return None
    first_line = combined.splitlines()[0].strip()
    return first_line[:160]


def _make_component_result(
    comp: Mapping[str, Any],
    *,
    required: bool,
    status: str,
    reason_code: str,
    reason: str,
    installed_version: str | None = None,
    verification_layer: str = "A_STATIC",
    remediation: str = "",
    evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "componentId": str(comp.get("componentId", "")),
        "componentName": str(comp.get("displayName", comp.get("componentId", ""))),
        "required": required,
        "requirementLevel": "required" if required else str(comp.get("requirementLevel", "optional")),
        "recommendedVersion": comp.get("recommendedVersion"),
        "installedVersion": installed_version,
        "verificationLayer": verification_layer,
        "status": status,
        "reasonCode": reason_code,
        "reason": reason,
        "downloadUrl": comp.get("downloadUrl"),
        "remediation": remediation,
        "evidence": dict(evidence or {}),
    }


def _collect_station_tool_hints(
    station_arg: str | None,
    data_home_arg: str | None,
    workspace: Path | None,
) -> dict[str, str]:
    hints: dict[str, str] = {}
    if not station_arg:
        return hints
    cand = Path(station_arg).expanduser()
    if not cand.is_file():
        data_home, _ = resolve_data_home(explicit=data_home_arg, workspace=workspace)
        station_name = station_arg if station_arg.endswith(".json") else f"{station_arg}.json"
        if any(sep in station_name for sep in ("/", "\\", "..")):
            return hints
        cand = data_home / "stations" / station_name
    if not cand.is_file():
        return hints
    try:
        station_data = load_json_file(cand)
    except (OSError, ValueError, json.JSONDecodeError):
        return hints
    if isinstance(station_data, dict):
        tools = station_data.get("tools")
        if isinstance(tools, dict):
            for key in ("jlinkInstallDir", "gdbPath", "keilPath"):
                val = tools.get(key)
                if isinstance(val, str) and val.strip():
                    hints[key] = val.strip()
    return hints


def _load_mcp_config_entries(
    mcp_config_path: Path | None,
    secrets_sink: list[str],
) -> tuple[dict[str, dict[str, Any]], str | None]:
    if mcp_config_path is None:
        return {}, None
    resolved = mcp_config_path.expanduser().resolve(strict=False)
    if not resolved.is_file():
        return {}, f"MCP config file not found: {resolved.as_posix()}"
    try:
        data = load_json_file(resolved)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {}, f"Failed to parse MCP config: {exc}"
    if not isinstance(data, dict):
        return {}, "MCP config root must be a JSON object."
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return {}, "MCP config missing 'mcpServers' object."
    out: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            continue
        env_map = cfg.get("env")
        if isinstance(env_map, dict):
            for ek, ev in env_map.items():
                if SECRET_KEY_RE.search(str(ek)) and isinstance(ev, str) and len(ev) >= 4:
                    secrets_sink.append(ev)
        out[str(name)] = cfg
    return out, None


def _match_mcp_entry(
    entries: Mapping[str, dict[str, Any]],
    keywords: Sequence[str],
) -> tuple[str | None, dict[str, Any] | None]:
    for name, cfg in entries.items():
        low_name = name.lower()
        args_text = " ".join(str(a) for a in cfg.get("args", [])).lower() if isinstance(cfg.get("args"), list) else ""
        if any(kw in low_name or kw in args_text for kw in keywords):
            return name, cfg
    return None, None


def _validate_probe_command(
    command: str,
    args: Sequence[str],
    *,
    entry_name: str,
    from_mcp_config: bool,
    trusted_entries: set[str],
    allow_python_mock: bool = False,
) -> tuple[bool, list[str], str, str]:
    """Validate an MCP launch command before subprocess execution (never shell=True)."""
    cmd_clean = command.strip()
    if not cmd_clean:
        return False, [], "UNTRUSTED_MCP_COMMAND", "Empty MCP launch command."
    cmd_base = Path(cmd_clean).name.lower()
    if cmd_base in BLOCKED_LAUNCH_BINARIES:
        return (
            False,
            [],
            "UNTRUSTED_MCP_COMMAND",
            f"Refusing blocked launch command '{cmd_base}' (no npx/shell/downloader execution allowed).",
        )
    if from_mcp_config and entry_name not in trusted_entries:
        return (
            False,
            [],
            "UNTRUSTED_MCP_COMMAND",
            f"MCP entry '{entry_name}' in --mcp-config is not listed in --trust-mcp-entry; refusing execution.",
        )

    str_args = [str(a) for a in args]
    if cmd_base in ALLOWED_NODE_BASENAMES:
        if len(str_args) != 1:
            return (
                False,
                [],
                "UNTRUSTED_MCP_COMMAND",
                "Expected exactly one local JS entrypoint argument for Node.js MCP runtime probe.",
            )
        entry_path = Path(str_args[0]).expanduser().resolve(strict=False)
        if entry_path.suffix.lower() not in ALLOWED_JS_EXTS:
            return (
                False,
                [],
                "UNTRUSTED_MCP_COMMAND",
                f"Entrypoint must be a local .js/.mjs/.cjs file, got '{entry_path.name}'.",
            )
        if not entry_path.is_file():
            return False, [], "MISSING_ENTRYPOINT", f"MCP entrypoint does not exist: {entry_path.as_posix()}"
        resolved_node = command if Path(command).is_file() else (shutil.which(command) or command)
        return True, [resolved_node, str(entry_path)], "OK", ""

    if allow_python_mock and cmd_base in ALLOWED_PYTHON_BASENAMES:
        script_args = [a for a in str_args if a != "-B"]
        if len(script_args) != 1 or not script_args[0].lower().endswith(".py"):
            return False, [], "UNTRUSTED_MCP_COMMAND", "Invalid Python mock script arguments."
        py_path = Path(script_args[0]).expanduser().resolve(strict=False)
        if not py_path.is_file():
            return False, [], "MISSING_ENTRYPOINT", f"Mock script does not exist: {py_path.as_posix()}"
        return True, [sys.executable, "-B", str(py_path)], "OK", ""

    return (
        False,
        [],
        "UNTRUSTED_MCP_COMMAND",
        f"Command '{cmd_base}' is not an allowlisted local Node.js MCP launcher.",
    )


def _terminate_proc_safely(proc: subprocess.Popen[bytes]) -> bool:
    """Ensure spawned MCP child exits cleanly with zero orphans."""
    if proc.poll() is not None:
        return True
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
        return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
        proc.wait(timeout=2.0)
    except (OSError, subprocess.SubprocessError):
        pass
    return proc.poll() is not None


def probe_mcp_stdio(
    argv: Sequence[str],
    *,
    timeout: float = 5.0,
    max_bytes: int = MAX_PROBE_BUFFER_BYTES,
) -> dict[str, Any]:
    """Send ONLY initialize, notifications/initialized, and tools/list to a validated local MCP server."""
    deadline = time.monotonic() + timeout
    proc: subprocess.Popen[bytes] | None = None
    stderr_chunks: list[bytes] = []
    stdout_lines: deque[bytes] = deque()
    total_stdout = 0
    total_stderr = 0
    overflow = False

    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
    except OSError as exc:
        return {
            "ok": False,
            "code": "MCP_PROBE_SPAWN_ERROR",
            "message": f"Failed to spawn MCP process: {exc}",
            "terminated": True,
        }

    eof_event = threading.Event()

    def _read_stdout() -> None:
        nonlocal total_stdout, overflow
        assert proc is not None and proc.stdout is not None
        try:
            while True:
                line = proc.stdout.readline(65536)
                if not line:
                    break
                total_stdout += len(line)
                if total_stdout > max_bytes:
                    overflow = True
                    break
                stdout_lines.append(line)
        except OSError:
            pass
        finally:
            eof_event.set()

    def _read_stderr() -> None:
        nonlocal total_stderr
        assert proc is not None and proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if total_stderr < 16384:
                    stderr_chunks.append(chunk[: max(0, 16384 - total_stderr)])
                total_stderr += len(chunk)
        except OSError:
            pass

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_read_stderr, daemon=True)
    t_out.start()
    t_err.start()

    try:
        assert proc.stdin is not None
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "firmware-debug-dep-check", "version": "1.0.0"},
            },
        }
        proc.stdin.write((json.dumps(init_req) + "\n").encode("utf-8"))
        proc.stdin.flush()

        server_info: dict[str, Any] = {}
        tools: list[dict[str, Any]] = []
        sent_tools_list = False
        got_tools_list = False

        while time.monotonic() < deadline:
            if overflow:
                return {
                    "ok": False,
                    "code": "MCP_PROBE_OUTPUT_LIMIT",
                    "message": f"MCP stdout exceeded {max_bytes} byte safety limit.",
                    "terminated": _terminate_proc_safely(proc),
                }
            while stdout_lines:
                raw_line = stdout_lines.popleft()
                text_line = raw_line.decode("utf-8", errors="replace").strip()
                if not text_line:
                    continue
                try:
                    msg = json.loads(text_line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") == 1 and isinstance(msg.get("result"), dict):
                    info = msg["result"].get("serverInfo")
                    if isinstance(info, dict):
                        server_info = info
                    if not sent_tools_list:
                        sent_tools_list = True
                        proc.stdin.write(
                            (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8")
                        )
                        proc.stdin.write(
                            (json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n").encode(
                                "utf-8"
                            )
                        )
                        proc.stdin.flush()
                elif msg.get("id") == 2:
                    if isinstance(msg.get("result"), dict) and isinstance(msg["result"].get("tools"), list):
                        tools = [t for t in msg["result"]["tools"] if isinstance(t, dict)]
                        got_tools_list = True
                        break
                    return {
                        "ok": False,
                        "code": "MCP_PROBE_PROTOCOL_ERROR",
                        "message": "Invalid tools/list response payload.",
                        "terminated": _terminate_proc_safely(proc),
                    }
            if got_tools_list:
                break
            if proc.poll() is not None and not stdout_lines and eof_event.is_set():
                stderr_tail = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()[:400]
                return {
                    "ok": False,
                    "code": "MCP_PROBE_EXITED_WITHOUT_CONTRACT",
                    "message": f"MCP server exited (code={proc.returncode}) before completing tools/list.",
                    "exitCode": proc.returncode,
                    "stderrTail": stderr_tail,
                    "terminated": True,
                }
            time.sleep(0.02)

        if not got_tools_list:
            terminated = _terminate_proc_safely(proc)
            return {
                "ok": False,
                "code": "MCP_PROBE_TIMEOUT",
                "message": f"MCP runtime probe timed out after {timeout:.2f}s.",
                "terminated": terminated,
            }

        return {
            "ok": True,
            "code": "OK",
            "serverInfo": server_info,
            "tools": tools,
            "terminated": _terminate_proc_safely(proc),
        }
    except (OSError, BrokenPipeError) as exc:
        rc = proc.poll()
        return {
            "ok": False,
            "code": "MCP_PROBE_EXITED_WITHOUT_CONTRACT",
            "message": f"MCP stdio pipe closed before contract completed: {exc}",
            "exitCode": rc,
            "terminated": _terminate_proc_safely(proc),
        }
    finally:
        terminated = _terminate_proc_safely(proc)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        t_out.join(timeout=0.5)
        t_err.join(timeout=0.5)
        _ = terminated


def _schema_types_match(observed_type: Any, allowed_types: Sequence[str]) -> bool:
    if observed_type is None:
        return True
    if isinstance(observed_type, str):
        return observed_type in allowed_types
    if isinstance(observed_type, list):
        return bool(observed_type) and all(isinstance(t, str) and t in allowed_types for t in observed_type)
    return False


def evaluate_mcp_contract(
    comp: Mapping[str, Any],
    *,
    runtime_version: str | None,
    observed_tools: Sequence[Mapping[str, Any]],
    fixture_data: Mapping[str, Any] | None,
    static_version: str | None = None,
    serial_ext_version: str | None = None,
) -> dict[str, Any]:
    """Compare live MCP initialize/tools/list response against single-source fixture and safety rules."""
    comp_id = str(comp.get("componentId", ""))
    recommended_version = str(comp.get("recommendedVersion") or "")
    accepted_versions = set(comp.get("acceptedVersions") or ([recommended_version] if recommended_version else []))
    required_tools = list(comp.get("requiredTools") or [])
    if not required_tools and isinstance(fixture_data, Mapping) and isinstance(fixture_data.get("tools"), Mapping):
        required_tools = list(fixture_data["tools"].keys())

    fixture_tools = fixture_data.get("tools", {}) if isinstance(fixture_data, Mapping) else {}
    observed_map: dict[str, Mapping[str, Any]] = {}
    for tool in observed_tools:
        name = tool.get("name")
        if isinstance(name, str) and name:
            observed_map[name] = tool

    observed_names = set(observed_map.keys())
    required_set = set(required_tools)
    missing_tools = sorted(required_set - observed_names)
    extra_tools = sorted(observed_names - required_set)

    # Check schema rules on present tools
    schema_errors: list[str] = []
    critical_rules = comp.get("criticalSchemaRules") or {}
    if isinstance(critical_rules, Mapping):
        for tool_name, rule in critical_rules.items():
            if tool_name not in observed_map or not isinstance(rule, Mapping):
                continue
            schema = observed_map[tool_name].get("inputSchema")
            if not isinstance(schema, Mapping):
                continue
            obs_req = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()
            expected_req = set(rule.get("expectedRequiredParams") or [])
            allowed_req = set(rule.get("allowedRequiredParams") or expected_req)
            added_req = sorted(obs_req - allowed_req)
            removed_req = sorted(expected_req - obs_req)
            if added_req:
                schema_errors.append(f"BREAKING_REQUIRED_PARAMS:{tool_name}:added={added_req}")
            if removed_req:
                schema_errors.append(f"BREAKING_REQUIRED_PARAMS:{tool_name}:removed={removed_req}")

            props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
            param_rules = rule.get("paramRules") if isinstance(rule.get("paramRules"), Mapping) else {}
            for p_name, p_rule in param_rules.items():
                if p_name not in props or not isinstance(props[p_name], Mapping) or not isinstance(p_rule, Mapping):
                    continue
                p_schema = props[p_name]
                allowed_types = p_rule.get("types")
                if isinstance(allowed_types, list) and not _schema_types_match(p_schema.get("type"), allowed_types):
                    schema_errors.append(
                        f"SCHEMA_TYPE_OR_ENUM_DRIFT:{tool_name}.{p_name}:type={p_schema.get('type')!r}"
                    )
                req_enum = p_rule.get("requiredEnumValues")
                if isinstance(req_enum, list):
                    obs_enum = p_schema.get("enum")
                    if not isinstance(obs_enum, list) or not set(req_enum).issubset(set(obs_enum)):
                        schema_errors.append(
                            f"SCHEMA_TYPE_OR_ENUM_DRIFT:{tool_name}.{p_name}:enum={obs_enum!r}"
                        )
                forbidden_defaults = p_rule.get("forbiddenDefaults")
                if isinstance(forbidden_defaults, list) and "default" in p_schema:
                    obs_def = p_schema.get("default")
                    if any(obs_def == fd and type(obs_def) is type(fd) for fd in forbidden_defaults):
                        schema_errors.append(
                            f"UNSAFE_DEFAULT_DRIFT:{tool_name}.{p_name}:default={obs_def!r}"
                        )

    # Note: legacy fixtures list param names without requiredness metadata, so
    # required-param add/remove checks are enforced strictly from criticalSchemaRules.
    _ = fixture_tools

    evidence: dict[str, Any] = {
        "runtimeVersion": runtime_version,
        "staticVersion": static_version,
        "observedToolCount": len(observed_names),
        "expectedToolCount": len(required_set),
        "missingTools": missing_tools,
        "extraTools": extra_tools,
        "schemaErrors": schema_errors,
        "layerCBehaviorNote": (
            "Layer B schema match does NOT prove Layer C behavioral or hardware safety "
            "(e.g., DEMCR RMW preservation, Windows MI async interrupt, or board recovery)."
        ),
    }

    # Special Serial-Agent 13-tool vs 14-tool distinction
    if comp_id == "serial-agent-mcp":
        if missing_tools == ["run_custom_command"] and not schema_errors:
            return {
                "status": "UNVERIFIED_VERSION",
                "reasonCode": "SERIAL_AGENT_13_TOOL_CANDIDATE",
                "reason": (
                    "Observed 13-tool Serial-Agent contract (missing run_custom_command), matching the unverified "
                    "npm @ranceowo/serial-agent-mcp@1.1.0 cache. NOT equivalent to 14-tool commit 69d1933."
                ),
                "remediation": (
                    "Build commit 69d19338ef1eface1efba3b879b65010380492fd and launch dist/serial-agent-mcp-1.1.0.js "
                    "paired with ranceowo.serialagent-vscode@1.2.1."
                ),
                "evidence": evidence,
            }
        if missing_tools:
            return {
                "status": "INCOMPATIBLE",
                "reasonCode": "MISSING_REQUIRED_TOOLS",
                "reason": f"Serial-Agent MCP is missing required tools: {missing_tools}",
                "remediation": "Use Serial-Agent commit 69d19338ef1eface1efba3b879b65010380492fd entrypoint dist/serial-agent-mcp-1.1.0.js.",
                "evidence": evidence,
            }
        if schema_errors:
            return {
                "status": "INCOMPATIBLE",
                "reasonCode": schema_errors[0].split(":", 1)[0],
                "reason": f"Serial-Agent MCP contract schema drift: {'; '.join(schema_errors)}",
                "remediation": "Pin Serial-Agent to commit 69d19338ef1eface1efba3b879b65010380492fd.",
                "evidence": evidence,
            }
        if serial_ext_version:
            ext_tuple = _parse_version_tuple(serial_ext_version)
            min_ext = _parse_version_tuple(str(comp.get("minimumExtensionVersionFor14Tools", "1.2.1")))
            if ext_tuple is not None and min_ext is not None and ext_tuple < min_ext:
                evidence["serialAgentExtVersion"] = serial_ext_version
                return {
                    "status": "INCOMPATIBLE",
                    "reasonCode": "SERIAL_AGENT_EXT_COUPLING_MISMATCH",
                    "reason": (
                        f"14-tool Serial-Agent MCP requires ranceowo.serialagent-vscode >= 1.2.1 "
                        f"(POST /api/custom/run), but detected extension {serial_ext_version}."
                    ),
                    "remediation": "Upgrade VS Code extension ranceowo.serialagent-vscode to 1.2.1.",
                    "evidence": evidence,
                }
        return {
            "status": "PASS",
            "reasonCode": "RUNTIME_CONTRACT_MATCH",
            "reason": (
                f"14-tool Serial-Agent MCP contract verified (Layer B; {len(extra_tools)} extra compatible tool(s))."
            ),
            "remediation": "",
            "evidence": evidence,
        }

    # General & jlink-mcp-fork evaluation
    if missing_tools:
        same_ver = runtime_version in accepted_versions
        if comp_id == "jlink-mcp-fork" and missing_tools == ["gdb_short_halt_experiment"] and len(observed_names) == 48:
            return {
                "status": "INCOMPATIBLE",
                "reasonCode": "UPSTREAM_48_TOOL_BASELINE",
                "reason": (
                    "Observed 48-tool upstream jlink-mcp baseline (missing gdb_short_halt_experiment). "
                    "Upstream v0.8.0 lacks safe DEMCR RMW disarm, exitPolicy, and Windows MI async interrupt."
                ),
                "remediation": "Build the companion jlink-mcp fork (0.8.0-fwdbg.2) from source instead of npx/upstream.",
                "evidence": evidence,
            }
        return {
            "status": "INCOMPATIBLE",
            "reasonCode": "CONTRACT_MISMATCH_FOR_VERSION" if same_ver else "MISSING_REQUIRED_TOOLS",
            "reason": f"Missing required tool(s) {missing_tools} (version={runtime_version!r}).",
            "remediation": "Rebuild or pin the companion jlink-mcp fork to 0.8.0-fwdbg.2.",
            "evidence": evidence,
        }

    if schema_errors:
        return {
            "status": "INCOMPATIBLE",
            "reasonCode": schema_errors[0].split(":", 1)[0],
            "reason": f"MCP contract schema incompatibility: {'; '.join(schema_errors)}",
            "remediation": "Rebuild or pin the companion jlink-mcp fork to 0.8.0-fwdbg.2.",
            "evidence": evidence,
        }

    if static_version and runtime_version and static_version != runtime_version:
        return {
            "status": "UNVERIFIED_VERSION",
            "reasonCode": "RUNTIME_SOURCE_VERSION_MISMATCH",
            "reason": (
                f"Source package.json version '{static_version}' differs from runtime serverInfo.version '{runtime_version}'."
            ),
            "remediation": "Rebuild out/mcp/standalone.js from the expected source tree so metadata matches runtime.",
            "evidence": evidence,
        }

    if runtime_version in accepted_versions:
        return {
            "status": "PASS",
            "reasonCode": "RUNTIME_CONTRACT_MATCH",
            "reason": (
                f"Runtime version '{runtime_version}' and {len(required_set)} required tools match Layer B contract "
                f"({len(extra_tools)} extra compatible tool(s)). Layer C hardware safety requires separate bench evidence."
            ),
            "remediation": "",
            "evidence": evidence,
        }

    return {
        "status": "UNVERIFIED_VERSION",
        "reasonCode": "UNVERIFIED_MCP_VERSION",
        "reason": (
            f"All {len(required_set)} tools match schema, but runtime version '{runtime_version}' is not in "
            f"verified baseline {sorted(accepted_versions)}. Schema match does NOT prove Layer C safe DEMCR/interrupt behavior."
        ),
        "remediation": "Verify provenance and Layer C behavior before using on DWT/CYCCNT-dependent targets, or pin 0.8.0-fwdbg.2.",
        "evidence": evidence,
    }


def _inspect_skills_conflicts(
    manifest: Mapping[str, Any],
    *,
    skills_dirs: Sequence[Path],
    skills_configs: Sequence[Path],
    allow_system_discovery: bool,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Inspect explicit Skill directories for self-Skill presence and third-party routing conflicts."""
    rules = manifest.get("skillConflictRules") or {}
    overlapping = set(rules.get("overlappingConflictNames") or DEFAULT_OVERLAPPING_SKILLS)
    optional_serial = set(rules.get("optionalSerialNames") or DEFAULT_OPTIONAL_SERIAL_SKILLS)
    non_overlapping = set(rules.get("nonOverlappingOptionalNames") or DEFAULT_NON_OVERLAPPING_SKILLS)
    upstream_serial_lf = str(rules.get("upstreamSerialSkillMdLfSha256") or "")

    # Parse any supplied skills.json configs (include_only / exclude)
    has_config = bool(skills_configs)
    excluded_names: set[str] = set()
    include_only_names: set[str] = set()
    has_include_only = False
    for cfg_path in skills_configs:
        resolved = cfg_path.expanduser().resolve(strict=False)
        if not resolved.is_file():
            continue
        try:
            cfg_data = load_json_file(resolved)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(cfg_data, dict):
            continue
        exc = cfg_data.get("exclude")
        if isinstance(exc, list):
            excluded_names.update(str(x).strip().lower() for x in exc)
        entries = cfg_data.get("entries")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if isinstance(entry.get("exclude"), list):
                    excluded_names.update(str(x).strip().lower() for x in entry["exclude"])
                if isinstance(entry.get("include_only"), list):
                    has_include_only = True
                    include_only_names.update(str(x).strip().lower() for x in entry["include_only"])

    # Determine directories to inspect (explicit only unless system discovery requested & no explicit list)
    dirs_to_scan: list[Path] = []
    if skills_dirs:
        dirs_to_scan = [p.expanduser().resolve(strict=False) for p in skills_dirs]
    elif allow_system_discovery:
        # Check repository skills/ only (no unbounded home/disk sweep)
        repo_skills = SCRIPT_DIR.parent / "skills"
        if repo_skills.is_dir():
            dirs_to_scan.append(repo_skills)

    self_found: dict[str, str] = {}
    findings: list[dict[str, Any]] = []

    for sdir in dirs_to_scan:
        if not sdir.is_dir():
            continue
        try:
            children = sorted(sdir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        child_names = {c.name.lower() for c in children if c.is_dir()}
        has_self_colocated = bool(child_names & SELF_SKILL_NAMES)
        for child in children:
            if not child.is_dir():
                continue
            cname = child.name.lower()
            skill_md = child / "SKILL.md"
            if not skill_md.is_file():
                continue
            if cname in SELF_SKILL_NAMES:
                self_found[cname] = child.as_posix()
                continue

            is_excluded = cname in excluded_names or (has_include_only and cname not in include_only_names)
            is_explicit_included = has_include_only and cname in include_only_names

            if cname in overlapping:
                if is_excluded:
                    findings.append({
                        "skillName": child.name,
                        "path": child.as_posix(),
                        "classification": "present_only_excluded",
                        "status": "PASS",
                        "reason": f"Overlapping third-party Skill '{child.name}' exists on disk but is excluded by skills config.",
                    })
                elif is_explicit_included or (has_self_colocated and not has_config):
                    findings.append({
                        "skillName": child.name,
                        "path": child.as_posix(),
                        "classification": "confirmed_conflict",
                        "status": "CONFLICT",
                        "reason": (
                            f"Overlapping Skill '{child.name}' is active alongside firmware-debug-agent "
                            f"(co-located or explicitly included without exclusion)."
                        ),
                    })
                else:
                    findings.append({
                        "skillName": child.name,
                        "path": child.as_posix(),
                        "classification": "possible_conflict",
                        "status": "PARTIAL",
                        "reason": (
                            f"Overlapping Skill '{child.name}' found without host exclusion config; "
                            "cannot confirm whether runtime routing loads it."
                        ),
                    })
            elif cname in optional_serial:
                lf_sha = _sha256_lf_file(skill_md)
                local_mod = bool(upstream_serial_lf and cname in ("serialagent", "serialagent-skill") and lf_sha != upstream_serial_lf)
                if is_excluded:
                    classification = "present_only_excluded"
                    st = "PASS"
                else:
                    classification = "enabled"
                    st = "PASS"
                findings.append({
                    "skillName": child.name,
                    "path": child.as_posix(),
                    "classification": classification,
                    "status": st,
                    "localModificationDetected": local_mod,
                    "skillMdLfSha256": lf_sha,
                    "reason": (
                        f"Optional serial Skill '{child.name}' is not required by firmware-debug-agent"
                        + (
                            "; local SKILL.md modification detected vs upstream commit 69d1933 (upstream lacks YAML frontmatter)."
                            if local_mod
                            else "."
                        )
                    ),
                })
            elif cname in non_overlapping:
                findings.append({
                    "skillName": child.name,
                    "path": child.as_posix(),
                    "classification": "present_only_excluded" if is_excluded else "enabled",
                    "status": "PASS" if is_excluded else "PARTIAL",
                    "reason": (
                        f"Non-overlapping Skill '{child.name}' is excluded (no conflict)."
                        if is_excluded
                        else f"Non-overlapping Skill '{child.name}' is unverified as a combined setup with firmware-debug-agent."
                    ),
                })

    return findings, self_found


def _read_self_version() -> str:
    manifest_file = SCRIPT_DIR.parent / ".skill-manifest.json"
    if manifest_file.is_file():
        try:
            data = load_json_file(manifest_file)
            if isinstance(data, dict) and isinstance(data.get("version"), str):
                return data["version"]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    dep_file = _default_manifest_path()
    if dep_file.is_file():
        try:
            data = load_json_file(dep_file)
            if isinstance(data, dict) and isinstance(data.get("projectVersion"), str):
                return data["projectVersion"]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return "unknown"


def _find_vscode_extension(ext_dir: Path | None, ext_id: str) -> tuple[str | None, Path | None]:
    if ext_dir is None or not ext_dir.is_dir():
        return None, None
    # Single-level check only (no recursive whole-disk scan)
    ext_json = ext_dir / "extensions.json"
    if ext_json.is_file():
        try:
            items = load_json_file(ext_json)
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    ident = item.get("identifier")
                    if isinstance(ident, dict) and str(ident.get("id", "")).lower() == ext_id.lower():
                        ver = item.get("version")
                        loc = item.get("location")
                        fs_path = Path(loc["fsPath"]) if isinstance(loc, dict) and isinstance(loc.get("fsPath"), str) else None
                        return (str(ver) if isinstance(ver, str) else None), fs_path
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    prefix = f"{ext_id.lower()}-"
    best_ver: str | None = None
    best_path: Path | None = None
    try:
        children = sorted(ext_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return None, None
    for child in children:
        if child.is_dir() and child.name.lower().startswith(prefix):
            pkg = child / "package.json"
            if pkg.is_file():
                try:
                    pkg_data = load_json_file(pkg)
                    if isinstance(pkg_data, dict) and isinstance(pkg_data.get("version"), str):
                        best_ver = pkg_data["version"]
                        best_path = child
                except (OSError, ValueError, json.JSONDecodeError):
                    pass
    return best_ver, best_path


def _inspect_bridge_file(
    bridge_path: Path,
    *,
    max_age_hours: float,
    secrets_sink: list[str],
) -> tuple[str, str, str, str | None, dict[str, Any]]:
    """Inspect bridge.json safely without ever exposing token contents."""
    if not bridge_path.is_file():
        return (
            "MISSING",
            "BRIDGE_FILE_MISSING",
            f"Bridge configuration file not found at {bridge_path.as_posix()}.",
            None,
            {"bridgeExists": False},
        )
    try:
        raw_text = bridge_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return (
            "INCOMPATIBLE",
            "BRIDGE_CONFIG_INVALID",
            f"Bridge file is corrupt or unreadable JSON: {exc}",
            None,
            {"bridgeExists": True, "jsonValid": False},
        )
    if not isinstance(data, dict):
        return (
            "INCOMPATIBLE",
            "BRIDGE_CONFIG_INVALID",
            "Bridge JSON root must be an object.",
            None,
            {"bridgeExists": True, "jsonValid": True},
        )

    token_val = data.get("token")
    token_present = isinstance(token_val, str) and bool(token_val.strip())
    if token_present:
        secrets_sink.append(token_val.strip())
    port_val = data.get("port")
    if not isinstance(port_val, int) or isinstance(port_val, bool) or not (1 <= port_val <= 65535):
        return (
            "INCOMPATIBLE",
            "BRIDGE_CONFIG_INVALID",
            "Bridge JSON has missing or invalid integer 'port' (must be 1..65535).",
            None,
            {"bridgeExists": True, "jsonValid": True, "tokenPresent": token_present},
        )

    age_hours = max(0.0, (time.time() - bridge_path.stat().st_mtime) / 3600.0)
    evidence: dict[str, Any] = {
        "bridgeExists": True,
        "jsonValid": True,
        "portValid": True,
        "port": port_val,
        "tokenPresent": token_present,
        "ageHours": round(age_hours, 2),
        "staleThresholdHours": max_age_hours,
        "tokenRedacted": True,
    }
    if not token_present:
        return (
            "INCOMPATIBLE",
            "BRIDGE_TOKEN_MISSING",
            "Bridge JSON is missing required auth token field (value not displayed).",
            None,
            evidence,
        )
    if age_hours > max_age_hours:
        return (
            "PARTIAL",
            "BRIDGE_STALE",
            f"Bridge config exists and is well-formed, but is stale ({age_hours:.1f}h > {max_age_hours:.1f}h); VS Code extension may be stopped.",
            "detected (stale)",
            evidence,
        )
    return (
        "PASS",
        "BRIDGE_FILE_PRESENT",
        "Bridge config is valid, fresh, and contains a redacted auth token (Layer A only; HTTP endpoint not probed).",
        "detected",
        evidence,
    )


def _locate_mcp_entrypoint(
    explicit_path: Path | None,
    mcp_entry: dict[str, Any] | None,
    *,
    preferred_rel: str,
    fallback_sibling: Path | None,
    is_serial_agent: bool,
) -> tuple[Path | None, Path | None, str | None, str | None]:
    """Return (repo_root, entrypoint_js, static_pkg_version, source_note)."""
    target_path: Path | None = None
    source_note: str | None = None

    if explicit_path is not None:
        target_path = explicit_path.expanduser().resolve(strict=False)
        source_note = "explicit_arg"
    elif mcp_entry is not None and isinstance(mcp_entry.get("args"), list) and mcp_entry["args"]:
        arg0 = Path(str(mcp_entry["args"][0])).expanduser()
        target_path = arg0.resolve(strict=False)
        source_note = "mcp_config"
    elif fallback_sibling is not None and fallback_sibling.exists():
        target_path = fallback_sibling.resolve(strict=False)
        source_note = "sibling_repo"

    if target_path is None:
        return None, None, None, source_note

    if target_path.is_file():
        entry_js = target_path
        # Climb up to find package.json (at most 3 levels)
        repo_dir: Path | None = None
        for ancestor in (entry_js.parent, entry_js.parent.parent, entry_js.parent.parent.parent):
            if (ancestor / "package.json").is_file():
                repo_dir = ancestor
                break
        static_ver = None
        if repo_dir is not None:
            try:
                pdata = load_json_file(repo_dir / "package.json")
                if isinstance(pdata, dict) and isinstance(pdata.get("version"), str):
                    static_ver = pdata["version"]
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        return repo_dir, entry_js, static_ver, source_note

    if target_path.is_dir():
        repo_dir = target_path
        static_ver = None
        if (repo_dir / "package.json").is_file():
            try:
                pdata = load_json_file(repo_dir / "package.json")
                if isinstance(pdata, dict) and isinstance(pdata.get("version"), str):
                    static_ver = pdata["version"]
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        preferred = repo_dir / preferred_rel
        if preferred.is_file():
            return repo_dir, preferred, static_ver, source_note
        if is_serial_agent:
            dist_dir = repo_dir / "dist"
            if dist_dir.is_dir():
                versioned = sorted(
                    p for p in dist_dir.glob("serial-agent-mcp-*.js") if p.is_file()
                )
                if versioned:
                    return repo_dir, versioned[-1], static_ver, source_note
                stub = dist_dir / "index.js"
                if stub.is_file():
                    return repo_dir, stub, static_ver, source_note
        return repo_dir, None, static_ver, source_note

    return None, target_path, None, source_note


def run_dependency_check(
    *,
    profile: str = "standard",
    runtime_probe: bool = False,
    manifest_path: Path | None = None,
    workspace: Path | None = None,
    station: str | None = None,
    data_home: str | None = None,
    mcp_config: Path | None = None,
    jlink_mcp_path: Path | None = None,
    serial_agent_mcp_path: Path | None = None,
    node_path: Path | None = None,
    npm_path: Path | None = None,
    jlink_dir: Path | None = None,
    gdb_path: Path | None = None,
    keil_path: Path | None = None,
    vscode_cli_path: Path | None = None,
    vscode_ext_dir: Path | None = None,
    bridge_file: Path | None = None,
    skills_dirs: Sequence[Path] = (),
    skills_configs: Sequence[Path] = (),
    trusted_mcp_entries: Sequence[str] = (),
    probe_timeout: float = 5.0,
    bridge_max_age_hours: float = 24.0,
    allow_system_discovery: bool = True,
    allow_python_mock: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Run offline-first dependency compatibility checks and return (exit_code, redacted_report)."""
    manifest, resolved_manifest = load_manifest(manifest_path)
    profiles = manifest.get("profiles", {})
    if profile not in profiles:
        raise ValueError(f"Unknown profile {profile!r}; expected one of {sorted(profiles)}")
    prof_spec = profiles[profile]
    required_ids = set(prof_spec.get("requiredComponents") or [])
    optional_ids = set(prof_spec.get("optionalComponents") or [])
    comp_map = {str(c["componentId"]): c for c in manifest.get("components", []) if isinstance(c, dict)}

    secrets_sink: list[str] = []
    station_hints = _collect_station_tool_hints(station, data_home, workspace)
    mcp_entries, mcp_cfg_err = _load_mcp_config_entries(mcp_config, secrets_sink)
    trusted_set = {str(x).strip() for x in trusted_mcp_entries if str(x).strip()}
    bounded_timeout = min(15.0, max(0.2 if allow_python_mock else 1.0, float(probe_timeout)))
    probed_count = 0

    results: list[dict[str, Any]] = []

    # Skill conflict & self-Skill inspection
    skill_findings, self_skills = _inspect_skills_conflicts(
        manifest,
        skills_dirs=skills_dirs,
        skills_configs=skills_configs,
        allow_system_discovery=allow_system_discovery,
    )

    # 1. Self repo & dual Skills
    self_ver = _read_self_version()
    c_agent = comp_map["firmware-debug-agent"]
    is_packaged_self = (SCRIPT_DIR.parent / ".skill-manifest.json").is_file()
    results.append(_make_component_result(
        c_agent,
        required="firmware-debug-agent" in required_ids,
        status="PASS",
        reason_code="SELF_PRESENT",
        reason=(
            "Running from standalone packaged Skill bundle (independent of source repository)."
            if is_packaged_self
            else "Running from firmware-debug-agent source repository."
        ),
        installed_version=self_ver,
        verification_layer="A_STATIC",
        evidence={
            "manifestPath": resolved_manifest.as_posix(),
            "packagedMode": is_packaged_self,
            "bundledContractsDir": (SCRIPT_DIR.parent / "contracts").is_dir(),
        },
    ))

    for skill_id in ("firmware-debug-workflow", "firmware-debug-gdb"):
        c_skill = comp_map[skill_id]
        found_path = self_skills.get(skill_id)
        if not found_path and not skills_dirs:
            # Check local source tree or standalone packaged Skill identity
            candidate_md = SCRIPT_DIR.parent / "skills" / skill_id / "SKILL.md"
            pkg_manifest = SCRIPT_DIR.parent / ".skill-manifest.json"
            if candidate_md.is_file():
                found_path = candidate_md.parent.as_posix()
            elif pkg_manifest.is_file():
                try:
                    pm = load_json_file(pkg_manifest)
                    if isinstance(pm, dict) and pm.get("skillName") == skill_id:
                        found_path = SCRIPT_DIR.parent.as_posix()
                except (OSError, ValueError, json.JSONDecodeError):
                    pass
        if found_path:
            results.append(_make_component_result(
                c_skill,
                required=skill_id in required_ids,
                status="PASS",
                reason_code="SKILL_PRESENT",
                reason=f"Skill '{skill_id}' found.",
                installed_version=self_ver,
                verification_layer="A_STATIC",
                evidence={"path": found_path},
            ))
        elif is_packaged_self and skill_id != (
            str(load_json_file(SCRIPT_DIR.parent / ".skill-manifest.json").get("skillName", ""))
            if (SCRIPT_DIR.parent / ".skill-manifest.json").is_file()
            else ""
        ):
            # Single-Skill standalone bundle intentionally contains only its own Skill
            results.append(_make_component_result(
                c_skill,
                required=False,
                status="PARTIAL",
                reason_code="PEER_SKILL_NOT_IN_SINGLE_BUNDLE",
                reason=f"Peer Skill '{skill_id}' is not part of this single-Skill standalone bundle.",
                installed_version=None,
                verification_layer="A_STATIC",
                remediation=f"Install {skill_id} separately when you need both peer Skills.",
            ))
        else:
            results.append(_make_component_result(
                c_skill,
                required=skill_id in required_ids,
                status="MISSING",
                reason_code="SKILL_MISSING",
                reason=f"Skill '{skill_id}' was not found in the inspected directories.",
                installed_version=None,
                verification_layer="A_STATIC",
                remediation="Package and install via scripts/package_skills.py or point --skills-dir to your Skill folder.",
            ))

    # 2. Python
    c_py = comp_map["python"]
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 10):
        results.append(_make_component_result(
            c_py,
            required="python" in required_ids,
            status="PASS",
            reason_code="VERSION_OK",
            reason="Python runtime satisfies >=3.10 stdlib-only requirement.",
            installed_version=py_ver,
            verification_layer="A_STATIC",
            evidence={"executable": sys.executable},
        ))
    else:
        results.append(_make_component_result(
            c_py,
            required="python" in required_ids,
            status="INCOMPATIBLE",
            reason_code="VERSION_TOO_OLD",
            reason=f"Python {py_ver} is older than required 3.10.",
            installed_version=py_ver,
            verification_layer="A_STATIC",
            remediation="Install Python 3.10 or newer from the official download URL.",
        ))

    # 3. Node.js & npm
    c_node = comp_map["nodejs-npm"]
    node_exec: Path | None = None
    if node_path is not None:
        cand = node_path.expanduser().resolve(strict=False)
        node_exec = cand if cand.is_file() else None
    elif allow_system_discovery:
        found = shutil.which("node")
        node_exec = Path(found) if found else None

    npm_exec: Path | None = None
    if npm_path is not None:
        cand = npm_path.expanduser().resolve(strict=False)
        npm_exec = cand if cand.is_file() else None
    elif allow_system_discovery:
        found = shutil.which("npm")
        npm_exec = Path(found) if found else None

    if node_exec is None:
        results.append(_make_component_result(
            c_node,
            required="nodejs-npm" in required_ids,
            status="MISSING",
            reason_code="TOOL_MISSING",
            reason="Node.js executable was not found.",
            remediation="Install Node.js 18+ LTS (includes npm) and ensure node is on PATH or pass --node-path.",
        ))
    else:
        raw_node_ver = _run_version_cmd(node_exec, ["--version"])
        ver_tuple = _parse_version_tuple(raw_node_ver)
        if ver_tuple is None:
            results.append(_make_component_result(
                c_node,
                required="nodejs-npm" in required_ids,
                status="UNKNOWN",
                reason_code="VERSION_UNREADABLE",
                reason=f"Node.js found at {node_exec.as_posix()} but version could not be read.",
                remediation="Verify the Node.js executable runs '--version' cleanly.",
                evidence={"nodePath": node_exec.as_posix()},
            ))
        elif ver_tuple < (18, 0, 0):
            results.append(_make_component_result(
                c_node,
                required="nodejs-npm" in required_ids,
                status="INCOMPATIBLE",
                reason_code="VERSION_TOO_OLD",
                reason=f"Node.js {raw_node_ver} is older than required >=18.0.0.",
                installed_version=raw_node_ver,
                remediation="Upgrade Node.js to 18+ LTS.",
                evidence={"nodePath": node_exec.as_posix()},
            ))
        else:
            npm_ver = _run_version_cmd(npm_exec, ["--version"]) if npm_exec else None
            st = "PASS" if npm_exec is not None else "PARTIAL"
            rc_code = "VERSION_OK" if npm_exec is not None else "NPM_MISSING"
            msg = (
                "Node.js and npm meet >=18.0.0 requirement."
                if npm_exec is not None
                else "Node.js meets >=18.0.0, but npm was not found (needed for source builds)."
            )
            results.append(_make_component_result(
                c_node,
                required="nodejs-npm" in required_ids,
                status=st,
                reason_code=rc_code,
                reason=msg,
                installed_version=raw_node_ver,
                evidence={"nodePath": node_exec.as_posix(), "npmVersion": npm_ver},
            ))

    # 4. SEGGER J-Link Software Pack
    c_jlink = comp_map["segger-jlink"]
    jlink_exe: Path | None = None
    jlink_dir_resolved: Path | None = None
    jlink_hint = jlink_dir or (Path(station_hints["jlinkInstallDir"]) if "jlinkInstallDir" in station_hints else None)
    if jlink_hint is not None:
        jd = jlink_hint.expanduser().resolve(strict=False)
        if jd.is_file():
            jlink_exe = jd
            jlink_dir_resolved = jd.parent
        elif jd.is_dir():
            jlink_dir_resolved = jd
            for cand_name in ("JLinkGDBServerCL.exe", "JLinkGDBServerCL", "JLink.exe", "JLinkExe"):
                if (jd / cand_name).is_file():
                    jlink_exe = jd / cand_name
                    break
    elif allow_system_discovery:
        for cand_name in ("JLinkGDBServerCL", "JLinkGDBServerCL.exe", "JLinkExe", "JLink.exe"):
            found = shutil.which(cand_name)
            if found:
                jlink_exe = Path(found)
                jlink_dir_resolved = jlink_exe.parent
                break

    if jlink_exe is None:
        results.append(_make_component_result(
            c_jlink,
            required="segger-jlink" in required_ids,
            status="MISSING",
            reason_code="TOOL_MISSING",
            reason="SEGGER J-Link Software Pack (JLinkGDBServerCL) was not found.",
            remediation="Install SEGGER J-Link Software Pack and set station.json tools.jlinkInstallDir or pass --jlink-dir.",
        ))
    else:
        folder_ver = None
        if jlink_dir_resolved is not None:
            m = re.search(r"JLink_V(\d+)([A-Za-z0-9._]*)", jlink_dir_resolved.name, re.IGNORECASE)
            if m:
                folder_ver = f"V{m.group(1)}{m.group(2)}"
        results.append(_make_component_result(
            c_jlink,
            required="segger-jlink" in required_ids,
            status="PASS",
            reason_code="TOOL_PRESENT",
            reason="SEGGER J-Link executable located (static check only; no probe connected).",
            installed_version=folder_ver or "installed (version unread)",
            evidence={"executable": jlink_exe.as_posix()},
        ))

    # 5. Arm GNU GDB
    c_gdb = comp_map["arm-gnu-gdb"]
    gdb_exe: Path | None = None
    gdb_hint = gdb_path or (Path(station_hints["gdbPath"]) if "gdbPath" in station_hints else None)
    if gdb_hint is not None:
        gd = gdb_hint.expanduser().resolve(strict=False)
        gdb_exe = gd if gd.is_file() else None
    elif allow_system_discovery:
        for cand_name in ("arm-none-eabi-gdb", "arm-none-eabi-gdb.exe", "gdb-multiarch"):
            found = shutil.which(cand_name)
            if found:
                gdb_exe = Path(found)
                break
    if gdb_exe is None:
        results.append(_make_component_result(
            c_gdb,
            required="arm-gnu-gdb" in required_ids,
            status="MISSING",
            reason_code="MISSING_GDB",
            reason="Arm GNU GDB (arm-none-eabi-gdb / gdb-multiarch) was not found.",
            remediation="Install Arm GNU Toolchain and configure station.json tools.gdbPath or pass --gdb-path.",
        ))
    else:
        gdb_ver_line = _run_version_cmd(gdb_exe, ["--version"])
        results.append(_make_component_result(
            c_gdb,
            required="arm-gnu-gdb" in required_ids,
            status="PASS",
            reason_code="TOOL_PRESENT",
            reason="Arm GNU GDB executable located (static check only; no target attached).",
            installed_version=gdb_ver_line or "installed (version unread)",
            evidence={"executable": gdb_exe.as_posix()},
        ))

    # 6. Keil MDK (µVision / UV4.exe) — strictly optional in both Standard and Full profiles
    c_keil = comp_map["keil-uv4"]
    keil_exe: Path | None = None
    keil_configured_raw: str | None = None
    if keil_path is not None:
        keil_configured_raw = str(keil_path)
    elif "keilPath" in station_hints:
        raw_hint = station_hints["keilPath"].strip()
        if raw_hint and not (raw_hint.startswith("<") and raw_hint.endswith(">")) and "PLACEHOLDER" not in raw_hint.upper():
            keil_configured_raw = raw_hint

    if keil_configured_raw is not None:
        kd = Path(keil_configured_raw).expanduser().resolve(strict=False)
        keil_exe = kd if kd.is_file() else None
        if keil_exe is None:
            results.append(_make_component_result(
                c_keil,
                required=False,
                status="PARTIAL",
                reason_code="OPTIONAL_CONFIG_MISMATCH",
                reason=(
                    f"Optional Keil MDK (µVision / UV4.exe) path is configured ({keil_configured_raw}) "
                    "but does not exist as a file."
                ),
                remediation="Fix tools.keilPath / --keil-path, or remove it if you do not build Keil projects.",
                evidence={"configuredPath": kd.as_posix()},
            ))
        else:
            results.append(_make_component_result(
                c_keil,
                required=False,
                status="PASS",
                reason_code="TOOL_PRESENT",
                reason="Optional Keil MDK (µVision / UV4.exe) located.",
                installed_version="installed (file check)",
                evidence={"executable": keil_exe.as_posix()},
            ))
    else:
        found = (shutil.which("UV4") or shutil.which("UV4.exe")) if allow_system_discovery else None
        keil_exe = Path(found) if found else None
        if keil_exe is None:
            results.append(_make_component_result(
                c_keil,
                required=False,
                status="NOT_INSTALLED",
                reason_code="OPTIONAL_NOT_INSTALLED",
                reason=(
                    "OPTIONAL / NOT_INSTALLED: Keil MDK (µVision / UV4.exe) is not installed. "
                    "Standard and Full base workflows and J-Link debugging/flashing with existing "
                    "ELF/AXF/BIN/HEX remain fully available. UV4.exe is required only when building "
                    "or flashing Keil .uvprojx/.uvproj projects (MDK 5 uses UV4.exe; Keil 4 is not required)."
                ),
            ))
        else:
            results.append(_make_component_result(
                c_keil,
                required=False,
                status="PASS",
                reason_code="TOOL_PRESENT",
                reason="Optional Keil MDK (µVision / UV4.exe) located on PATH.",
                installed_version="installed (file check)",
                evidence={"executable": keil_exe.as_posix()},
            ))

    # 7. VS Code & Serial-Agent extension (required for full profile)
    vscode_needed = "vscode" in required_ids
    ext_version_found: str | None = None
    ext_dir_effective: Path | None = vscode_ext_dir
    if ext_dir_effective is None and allow_system_discovery:
        default_ext = Path.home() / ".vscode" / "extensions"
        if default_ext.is_dir():
            ext_dir_effective = default_ext

    if vscode_needed or vscode_cli_path is not None or vscode_ext_dir is not None:
        c_vscode = comp_map["vscode"]
        code_exe: Path | None = None
        if vscode_cli_path is not None:
            vc = vscode_cli_path.expanduser().resolve(strict=False)
            code_exe = vc if vc.is_file() else None
        elif allow_system_discovery:
            found = shutil.which("code") or shutil.which("code.cmd")
            code_exe = Path(found) if found else None
        if code_exe is None:
            results.append(_make_component_result(
                c_vscode,
                required=vscode_needed,
                status="MISSING",
                reason_code="TOOL_MISSING",
                reason="Visual Studio Code CLI ('code') was not found (required for Full profile Serial-Agent Bridge).",
                remediation="Install VS Code >=1.85.0 or switch to --profile standard if you do not need Serial-Agent.",
            ))
        else:
            raw_code_ver = _run_version_cmd(code_exe, ["--version"])
            vt = _parse_version_tuple(raw_code_ver)
            if vt is None:
                results.append(_make_component_result(
                    c_vscode,
                    required=vscode_needed,
                    status="UNKNOWN",
                    reason_code="VERSION_UNREADABLE",
                    reason="VS Code executable found, but '--version' output could not be parsed.",
                    evidence={"codePath": code_exe.as_posix()},
                ))
            elif vt < (1, 85, 0):
                results.append(_make_component_result(
                    c_vscode,
                    required=vscode_needed,
                    status="INCOMPATIBLE",
                    reason_code="VERSION_TOO_OLD",
                    reason=f"VS Code {raw_code_ver} is older than required >=1.85.0 for ranceowo.serialagent-vscode@1.2.1.",
                    installed_version=raw_code_ver,
                    remediation="Upgrade VS Code to >=1.85.0.",
                    evidence={"codePath": code_exe.as_posix()},
                ))
            else:
                results.append(_make_component_result(
                    c_vscode,
                    required=vscode_needed,
                    status="PASS",
                    reason_code="VERSION_OK",
                    reason="VS Code satisfies >=1.85.0 requirement.",
                    installed_version=raw_code_ver,
                    evidence={"codePath": code_exe.as_posix()},
                ))

        c_ext = comp_map["serial-agent-vscode-ext"]
        ext_id = str(c_ext.get("extensionId", "ranceowo.serialagent-vscode"))
        ext_version_found, ext_path = _find_vscode_extension(ext_dir_effective, ext_id)
        if ext_version_found is None:
            results.append(_make_component_result(
                c_ext,
                required="serial-agent-vscode-ext" in required_ids,
                status="MISSING",
                reason_code="EXTENSION_MISSING",
                reason=f"VS Code extension '{ext_id}' was not found.",
                remediation=f"Install {ext_id}@1.2.1 from the VS Code Marketplace or pass --vscode-ext-dir.",
            ))
        else:
            ext_tuple = _parse_version_tuple(ext_version_found)
            if ext_tuple is not None and ext_tuple < (1, 2, 1):
                results.append(_make_component_result(
                    c_ext,
                    required="serial-agent-vscode-ext" in required_ids,
                    status="INCOMPATIBLE",
                    reason_code="SERIAL_AGENT_EXT_COUPLING_MISMATCH",
                    reason=(
                        f"Extension '{ext_id}' version {ext_version_found} is older than 1.2.1 "
                        "and lacks POST /api/custom/run required by 14-tool Serial-Agent MCP."
                    ),
                    installed_version=ext_version_found,
                    remediation="Upgrade ranceowo.serialagent-vscode to 1.2.1.",
                    evidence={"path": ext_path.as_posix() if ext_path else None},
                ))
            elif ext_version_found == "1.2.1":
                results.append(_make_component_result(
                    c_ext,
                    required="serial-agent-vscode-ext" in required_ids,
                    status="PASS",
                    reason_code="VERSION_OK",
                    reason=f"Extension '{ext_id}' matches recommended verified version 1.2.1.",
                    installed_version=ext_version_found,
                    evidence={"path": ext_path.as_posix() if ext_path else None},
                ))
            else:
                results.append(_make_component_result(
                    c_ext,
                    required="serial-agent-vscode-ext" in required_ids,
                    status="UNVERIFIED_VERSION",
                    reason_code="UNVERIFIED_EXTENSION_VERSION",
                    reason=(
                        f"Extension '{ext_id}' version {ext_version_found} differs from verified baseline 1.2.1."
                    ),
                    installed_version=ext_version_found,
                    remediation="Pin ranceowo.serialagent-vscode to 1.2.1 until compatibility is verified.",
                    evidence={"path": ext_path.as_posix() if ext_path else None},
                ))

    # 8. Helper for MCP servers (jlink-mcp-fork and serial-agent-mcp)
    def _check_mcp_server(comp_id: str, explicit: Path | None, keywords: Sequence[str], is_serial: bool) -> None:
        nonlocal probed_count
        comp = comp_map[comp_id]
        req = comp_id in required_ids
        if not req and explicit is None and not is_serial:
            pass
        if not req and explicit is None and is_serial:
            # Standard profile does not require Serial-Agent MCP
            return

        entry_name, entry_cfg = _match_mcp_entry(mcp_entries, keywords)
        fallback = None
        if allow_system_discovery and not is_serial:
            sib = SCRIPT_DIR.parent.parent / "jlink-mcp"
            if (sib / "package.json").is_file():
                fallback = sib
        repo_dir, entry_js, static_ver, source_note = _locate_mcp_entrypoint(
            explicit,
            entry_cfg,
            preferred_rel=str(comp.get("recommendedEntrypoint", "")),
            fallback_sibling=fallback,
            is_serial_agent=is_serial,
        )

        # Validate untrusted mcp_config command explicitly when --runtime-probe requested
        if runtime_probe and entry_cfg is not None and explicit is None:
            raw_cmd = str(entry_cfg.get("command", ""))
            raw_args = entry_cfg.get("args", []) if isinstance(entry_cfg.get("args"), list) else []
            ok_cmd, argv_cmd, cmd_code, cmd_msg = _validate_probe_command(
                raw_cmd,
                raw_args,
                entry_name=entry_name or comp_id,
                from_mcp_config=True,
                trusted_entries=trusted_set,
                allow_python_mock=allow_python_mock,
            )
            if not ok_cmd:
                results.append(_make_component_result(
                    comp,
                    required=req,
                    status="INCOMPATIBLE" if cmd_code == "UNTRUSTED_MCP_COMMAND" else "MISSING",
                    reason_code=cmd_code,
                    reason=cmd_msg,
                    installed_version=static_ver,
                    verification_layer="B_RUNTIME_CONTRACT",
                    remediation=(
                        "Use 'node' pointing to a local built entrypoint and explicitly authorize via --trust-mcp-entry "
                        f"{entry_name or comp_id}."
                    ),
                    evidence={"mcpEntry": entry_name, "source": source_note},
                ))
                return
            probe_argv: list[str] | None = argv_cmd
        else:
            probe_argv = None

        # Detect blocked npx command in static mcp_config inspection too
        if entry_cfg is not None and explicit is None:
            raw_cmd_base = Path(str(entry_cfg.get("command", ""))).name.lower()
            if raw_cmd_base in BLOCKED_LAUNCH_BINARIES:
                results.append(_make_component_result(
                    comp,
                    required=req,
                    status="INCOMPATIBLE",
                    reason_code="UNTRUSTED_MCP_COMMAND",
                    reason=(
                        f"MCP config entry '{entry_name}' uses blocked launcher '{raw_cmd_base}' "
                        "(e.g., npx pulls unpatched upstream packages instead of the verified local build)."
                    ),
                    installed_version=static_ver,
                    verification_layer="A_STATIC",
                    remediation="Replace npx/shell launch with 'node' pointing to the verified local built entrypoint.",
                    evidence={"mcpEntry": entry_name, "command": raw_cmd_base},
                ))
                return

        if entry_js is None or not entry_js.is_file():
            results.append(_make_component_result(
                comp,
                required=req,
                status="MISSING",
                reason_code="MCP_MISSING" if entry_js is None else "MISSING_ENTRYPOINT",
                reason=(
                    f"{comp['displayName']} entrypoint was not found."
                    if entry_js is None
                    else f"Configured entrypoint does not exist: {entry_js.as_posix()}"
                ),
                installed_version=static_ver,
                verification_layer="A_STATIC",
                remediation=(
                    f"Build from source ({comp.get('recommendedEntrypoint')}) and pass --{comp_id.replace('-fork', '')}-path or --mcp-config."
                ),
                evidence={"repoDir": repo_dir.as_posix() if repo_dir else None, "source": source_note},
            ))
            return

        # Serial-Agent broken dist/index.js stub check
        if is_serial:
            fsize = entry_js.stat().st_size
            if entry_js.name.lower() == "index.js" or fsize <= STUB_MAX_BYTES:
                results.append(_make_component_result(
                    comp,
                    required=req,
                    status="INCOMPATIBLE",
                    reason_code="BROKEN_STUB_ENTRYPOINT",
                    reason=(
                        f"Entrypoint '{entry_js.name}' ({fsize} B) is a known broken stub that can silently exit empty."
                    ),
                    installed_version=static_ver,
                    verification_layer="A_STATIC",
                    remediation="Point to dist/serial-agent-mcp-1.1.0.js built from commit 69d19338ef1eface1efba3b879b65010380492fd.",
                    evidence={"entrypoint": entry_js.as_posix(), "sizeBytes": fsize},
                ))
                return

        # Runtime probe path (Layer B)
        if runtime_probe:
            if probe_argv is None:
                launcher = (
                    (sys.executable if allow_python_mock and entry_js.suffix.lower() == ".py" else (str(node_exec) if node_exec else "node"))
                )
                ok_cmd, probe_argv, cmd_code, cmd_msg = _validate_probe_command(
                    launcher,
                    [str(entry_js)],
                    entry_name=comp_id,
                    from_mcp_config=False,
                    trusted_entries=trusted_set,
                    allow_python_mock=allow_python_mock,
                )
                if not ok_cmd:
                    results.append(_make_component_result(
                        comp,
                        required=req,
                        status="INCOMPATIBLE",
                        reason_code=cmd_code,
                        reason=cmd_msg,
                        installed_version=static_ver,
                        verification_layer="B_RUNTIME_CONTRACT",
                        remediation="Ensure Node.js 18+ is available and pass a valid local JS entrypoint.",
                    ))
                    return
            if probed_count >= MAX_PROBE_SERVERS:
                results.append(_make_component_result(
                    comp,
                    required=req,
                    status="UNKNOWN",
                    reason_code="PROBE_LIMIT_REACHED",
                    reason="Runtime probe server count cap reached.",
                    installed_version=static_ver,
                    verification_layer="B_RUNTIME_CONTRACT",
                ))
                return
            probed_count += 1
            probe_res = probe_mcp_stdio(probe_argv, timeout=bounded_timeout)
            if not probe_res["ok"]:
                results.append(_make_component_result(
                    comp,
                    required=req,
                    status="UNKNOWN" if probe_res["code"] == "MCP_PROBE_TIMEOUT" else "INCOMPATIBLE",
                    reason_code=str(probe_res["code"]),
                    reason=str(probe_res["message"]),
                    installed_version=static_ver,
                    verification_layer="B_RUNTIME_CONTRACT",
                    remediation="Inspect the MCP build and ensure initialize/tools/list responds cleanly over stdio.",
                    evidence={
                        "entrypoint": entry_js.as_posix(),
                        "terminated": probe_res.get("terminated"),
                        "exitCode": probe_res.get("exitCode"),
                    },
                ))
                return

            fixture_rel = comp.get("contractFixture")
            fixture_path = resolve_contract_fixture(str(fixture_rel), resolved_manifest) if fixture_rel else None
            fixture_data = load_json_file(fixture_path) if fixture_path else None
            srv_ver = probe_res.get("serverInfo", {}).get("version")
            eval_res = evaluate_mcp_contract(
                comp,
                runtime_version=str(srv_ver) if isinstance(srv_ver, str) else None,
                observed_tools=probe_res.get("tools") or [],
                fixture_data=fixture_data if isinstance(fixture_data, dict) else None,
                static_version=static_ver,
                serial_ext_version=ext_version_found,
            )
            eval_res["evidence"]["entrypoint"] = entry_js.as_posix()
            eval_res["evidence"]["fixturePath"] = fixture_path.as_posix() if fixture_path else None
            results.append(_make_component_result(
                comp,
                required=req,
                status=eval_res["status"],
                reason_code=eval_res["reasonCode"],
                reason=eval_res["reason"],
                installed_version=str(srv_ver) if isinstance(srv_ver, str) else static_ver,
                verification_layer="B_RUNTIME_CONTRACT",
                remediation=eval_res["remediation"],
                evidence=eval_res["evidence"],
            ))
            return

        # Static-only check (Layer A)
        if is_serial:
            try:
                js_text = entry_js.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                js_text = ""
            has_custom_cmd = "run_custom_command" in js_text
            if not has_custom_cmd:
                results.append(_make_component_result(
                    comp,
                    required=req,
                    status="UNVERIFIED_VERSION",
                    reason_code="SERIAL_AGENT_13_TOOL_CANDIDATE",
                    reason=(
                        "Static entrypoint lacks 'run_custom_command' marker (matches unverified 13-tool npm 1.1.0, "
                        "not equivalent to 14-tool commit 69d1933). Re-run with --runtime-probe for Layer B confirmation."
                    ),
                    installed_version=static_ver,
                    verification_layer="A_STATIC",
                    remediation="Build commit 69d19338ef1eface1efba3b879b65010380492fd -> dist/serial-agent-mcp-1.1.0.js.",
                    evidence={"entrypoint": entry_js.as_posix(), "source": source_note},
                ))
                return
            if ext_version_found:
                ext_t = _parse_version_tuple(ext_version_found)
                if ext_t is not None and ext_t < (1, 2, 1):
                    results.append(_make_component_result(
                        comp,
                        required=req,
                        status="INCOMPATIBLE",
                        reason_code="SERIAL_AGENT_EXT_COUPLING_MISMATCH",
                        reason=(
                            f"14-tool Serial-Agent MCP requires ranceowo.serialagent-vscode >= 1.2.1; found {ext_version_found}."
                        ),
                        installed_version=static_ver,
                        verification_layer="A_STATIC",
                        remediation="Upgrade ranceowo.serialagent-vscode to 1.2.1.",
                        evidence={"entrypoint": entry_js.as_posix(), "serialAgentExtVersion": ext_version_found},
                    ))
                    return
            results.append(_make_component_result(
                comp,
                required=req,
                status="PASS",
                reason_code="STATIC_PRESENT",
                reason="Serial-Agent MCP entrypoint present with 14-tool marker (Layer A only; use --runtime-probe for Layer B).",
                installed_version=static_ver,
                verification_layer="A_STATIC",
                evidence={"entrypoint": entry_js.as_posix(), "source": source_note},
            ))
            return

        # Static jlink-mcp-fork check
        accepted = set(comp.get("acceptedVersions") or [])
        if static_ver in accepted:
            results.append(_make_component_result(
                comp,
                required=req,
                status="PASS",
                reason_code="STATIC_PRESENT",
                reason=(
                    f"Companion jlink-mcp fork entrypoint and package.json '{static_ver}' present "
                    "(Layer A only; run --runtime-probe for Layer B schema check; Layer C requires bench verification)."
                ),
                installed_version=static_ver,
                verification_layer="A_STATIC",
                evidence={"entrypoint": entry_js.as_posix(), "source": source_note},
            ))
        elif static_ver is None:
            results.append(_make_component_result(
                comp,
                required=req,
                status="UNVERIFIED_VERSION",
                reason_code="STATIC_VERSION_UNKNOWN",
                reason="jlink-mcp entrypoint found, but package.json version could not be determined statically.",
                installed_version=None,
                verification_layer="A_STATIC",
                remediation="Run --runtime-probe to inspect serverInfo.version and all 49 tools.",
                evidence={"entrypoint": entry_js.as_posix(), "source": source_note},
            ))
        else:
            results.append(_make_component_result(
                comp,
                required=req,
                status="UNVERIFIED_VERSION",
                reason_code="UNVERIFIED_MCP_VERSION",
                reason=f"jlink-mcp package.json version '{static_ver}' is not in verified baseline {sorted(accepted)}.",
                installed_version=static_ver,
                verification_layer="A_STATIC",
                remediation="Pin the companion fork to 0.8.0-fwdbg.2 and verify Layer B/C compatibility.",
                evidence={"entrypoint": entry_js.as_posix(), "source": source_note},
            ))

    _check_mcp_server("jlink-mcp-fork", jlink_mcp_path, ("jlink-mcp", "jlink"), False)
    _check_mcp_server("serial-agent-mcp", serial_agent_mcp_path, ("serial-agent", "serialagent"), True)

    # 9. Serial-Agent Bridge (Full profile or explicit --bridge-file)
    if "serial-agent-bridge" in required_ids or bridge_file is not None:
        c_bridge = comp_map["serial-agent-bridge"]
        b_path = bridge_file.expanduser().resolve(strict=False) if bridge_file else (Path.home() / ".serialagent" / "bridge.json")
        b_status, b_code, b_reason, b_ver, b_ev = _inspect_bridge_file(
            b_path,
            max_age_hours=bridge_max_age_hours,
            secrets_sink=secrets_sink,
        )
        results.append(_make_component_result(
            c_bridge,
            required="serial-agent-bridge" in required_ids,
            status=b_status,
            reason_code=b_code,
            reason=b_reason,
            installed_version=b_ver,
            verification_layer="A_STATIC",
            remediation=(
                "Open VS Code with ranceowo.serialagent-vscode@1.2.1 enabled so it writes a fresh bridge.json."
                if b_status != "PASS"
                else ""
            ),
            evidence=b_ev,
        ))

    # 10. Non-required upstream Skill conflict rollup (absence = healthy PASS!)
    c_conflict_status = "PASS"
    c_conflict_code = "NOT_INSTALLED_NORMAL"
    c_conflict_reason = "No conflicting upstream third-party Skills detected (not installing duplicate upstream Skills is normal)."
    if any(f["status"] == "CONFLICT" for f in skill_findings):
        c_conflict_status = "CONFLICT"
        c_conflict_code = "SKILL_ROUTING_CONFLICT"
        names = [f["skillName"] for f in skill_findings if f["status"] == "CONFLICT"]
        c_conflict_reason = f"Confirmed routing conflict with active overlapping Skill(s): {', '.join(names)}."
    elif any(f["status"] == "PARTIAL" for f in skill_findings):
        c_conflict_status = "PARTIAL"
        c_conflict_code = "POSSIBLE_SKILL_CONFLICT"
        names = [f["skillName"] for f in skill_findings if f["status"] == "PARTIAL"]
        c_conflict_reason = (
            f"Found third-party Skill(s) without exclusion confirmation: {', '.join(names)}. "
            "Verify host skills.json include_only/exclude settings."
        )
    elif skill_findings:
        c_conflict_reason = "Only excluded or non-conflicting optional third-party Skills were observed."

    skill_conflict_result = {
        "componentId": "upstream-skill-conflicts",
        "componentName": "Upstream Duplicate / Conflicting Skills Check",
        "required": True,
        "requirementLevel": "guard",
        "recommendedVersion": "none (do not install duplicate upstream Skills)",
        "installedVersion": None,
        "verificationLayer": "A_STATIC",
        "status": c_conflict_status,
        "reasonCode": c_conflict_code,
        "reason": c_conflict_reason,
        "downloadUrl": None,
        "remediation": (
            "Exclude overlapping Skills via host skills.json include_only/exclude instead of editing third-party packages."
            if c_conflict_status in ("CONFLICT", "PARTIAL")
            else ""
        ),
        "evidence": {"findings": skill_findings},
    }
    results.append(skill_conflict_result)

    # MCP config parse error guard
    if mcp_cfg_err:
        results.append({
            "componentId": "mcp-config-file",
            "componentName": "Supplied MCP Configuration File",
            "required": True,
            "requirementLevel": "input",
            "recommendedVersion": None,
            "installedVersion": None,
            "verificationLayer": "A_STATIC",
            "status": "UNKNOWN",
            "reasonCode": "MCP_CONFIG_ERROR",
            "reason": mcp_cfg_err,
            "downloadUrl": None,
            "remediation": "Verify --mcp-config points to a readable valid JSON file with an 'mcpServers' object.",
            "evidence": {},
        })

    # Overall profile status rollup (optional NOT_INSTALLED never degrades PASS -> PARTIAL)
    req_statuses = [r["status"] for r in results if r["required"]]
    any_partial = any(r["status"] == "PARTIAL" for r in results)
    if "INCOMPATIBLE" in req_statuses:
        overall = "INCOMPATIBLE"
    elif "CONFLICT" in req_statuses:
        overall = "CONFLICT"
    elif "MISSING" in req_statuses:
        overall = "MISSING"
    elif "UNKNOWN" in req_statuses:
        overall = "UNKNOWN"
    elif "UNVERIFIED_VERSION" in req_statuses:
        overall = "UNVERIFIED_VERSION"
    elif any_partial:
        overall = "PARTIAL"
    else:
        overall = "PASS"

    report: dict[str, Any] = {
        "schemaVersion": 1,
        "tool": "check_dependencies.py",
        "profile": profile,
        "projectVersion": manifest.get("projectVersion"),
        "manifestCheckedAt": manifest.get("checkedAt"),
        "overallStatus": overall,
        "exitCode": EXIT_CODES[overall],
        "offlineOnly": not runtime_probe,
        "runtimeProbeExecuted": runtime_probe,
        "hardwareAccessed": False,
        "environmentModified": False,
        "upstreamMetadataNotice": manifest.get("upstreamMetadataNotice"),
        "components": results,
    }
    redacted = _redact_obj(report, secrets_sink)
    return int(EXIT_CODES[overall]), redacted


def _render_human_report(report: Mapping[str, Any]) -> str:
    lines = [
        f"Dependency Check ({report['profile']} profile) - Overall: {report['overallStatus']} (exit={report['exitCode']})",
        f"Manifest baseline: {report.get('projectVersion')} (checkedAt: {report.get('manifestCheckedAt')}, static snapshot)",
        f"Mode: {'offline-static' if report.get('offlineOnly') else 'static+runtime-probe'} | hardwareAccessed={report.get('hardwareAccessed')} | environmentModified={report.get('environmentModified')}",
        "",
    ]
    lines.append(f"{'Component':<28} {'Req':<4} {'Layer':<18} {'Status':<26} {'Installed':<22} Recommended")
    lines.append("-" * 124)
    for item in report.get("components", []):
        req_lbl = "yes" if item.get("required") else "opt"
        raw_status = str(item.get("status"))
        status_lbl = (
            "OPTIONAL / NOT_INSTALLED"
            if (not item.get("required") and raw_status == "NOT_INSTALLED")
            else raw_status
        )
        inst = str(item.get("installedVersion") or "-")[:21]
        rec = str(item.get("recommendedVersion") or "-")[:28]
        lines.append(
            f"{str(item.get('componentId')):<28} {req_lbl:<4} {str(item.get('verificationLayer')):<18} "
            f"{status_lbl:<26} {inst:<22} {rec}"
        )
        if raw_status == "NOT_INSTALLED":
            lines.append(f"  Info [{item.get('reasonCode')}]: {item.get('reason')}")
        elif raw_status != "PASS":
            lines.append(f"  Reason [{item.get('reasonCode')}]: {item.get('reason')}")
            if item.get("downloadUrl"):
                lines.append(f"  Official URL: {item.get('downloadUrl')}")
            if item.get("remediation"):
                lines.append(f"  Remediation: {item.get('remediation')}")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Offline-first dependency & MCP contract compatibility checker for firmware-debug-agent. "
            "Never installs/updates tools or touches hardware."
        )
    )
    parser.add_argument("--profile", choices=("standard", "full"), default="standard", help="Target profile to check.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    parser.add_argument(
        "--runtime-probe",
        action="store_true",
        help="Explicit opt-in Layer B stdio probe (initialize + notifications/initialized + tools/list only).",
    )
    parser.add_argument("--manifest", help="Optional path to dependencies.json manifest.")
    parser.add_argument("--workspace", help="Optional firmware workspace directory.")
    parser.add_argument("--station", help="Optional station ID or JSON path for tool path hints.")
    parser.add_argument("--data-home", help="Optional FIRMWARE_DEBUG_HOME override.")
    parser.add_argument("--mcp-config", help="Optional MCP JSON config file (never auto-executed without --trust-mcp-entry).")
    parser.add_argument("--jlink-mcp-path", help="Explicit local path to jlink-mcp repo or out/mcp/standalone.js.")
    parser.add_argument("--serial-agent-mcp-path", help="Explicit local path to Serial-Agent repo or dist/serial-agent-mcp-1.1.0.js.")
    parser.add_argument("--node-path", help="Explicit Node.js executable path.")
    parser.add_argument("--npm-path", help="Explicit npm executable path.")
    parser.add_argument("--jlink-dir", help="Explicit SEGGER J-Link install directory or executable.")
    parser.add_argument("--gdb-path", help="Explicit Arm GNU GDB executable path.")
    parser.add_argument("--keil-path", help="Explicit optional Keil UV4 executable path.")
    parser.add_argument("--vscode-cli-path", help="Explicit VS Code CLI executable path.")
    parser.add_argument("--vscode-ext-dir", help="Explicit VS Code extensions directory.")
    parser.add_argument("--bridge-file", help="Explicit Serial-Agent bridge.json path.")
    parser.add_argument("--skills-dir", action="append", default=[], help="Skill directory to inspect (repeatable).")
    parser.add_argument("--skills-config", action="append", default=[], help="skills.json config path (repeatable).")
    parser.add_argument(
        "--trust-mcp-entry",
        action="append",
        default=[],
        help="Explicitly trust a named server entry in --mcp-config for --runtime-probe (repeatable).",
    )
    parser.add_argument("--probe-timeout", type=float, default=5.0, help="Runtime probe timeout in seconds (1.0..15.0).")
    parser.add_argument("--bridge-max-age-hours", type=float, default=24.0, help="Bridge staleness threshold in hours.")
    parser.add_argument(
        "--no-system-discovery",
        action="store_true",
        help="Disable PATH / home-dir checks and rely strictly on explicit arguments.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        code, report = run_dependency_check(
            profile=args.profile,
            runtime_probe=args.runtime_probe,
            manifest_path=Path(args.manifest) if args.manifest else None,
            workspace=Path(args.workspace) if args.workspace else None,
            station=args.station,
            data_home=args.data_home,
            mcp_config=Path(args.mcp_config) if args.mcp_config else None,
            jlink_mcp_path=Path(args.jlink_mcp_path) if args.jlink_mcp_path else None,
            serial_agent_mcp_path=Path(args.serial_agent_mcp_path) if args.serial_agent_mcp_path else None,
            node_path=Path(args.node_path) if args.node_path else None,
            npm_path=Path(args.npm_path) if args.npm_path else None,
            jlink_dir=Path(args.jlink_dir) if args.jlink_dir else None,
            gdb_path=Path(args.gdb_path) if args.gdb_path else None,
            keil_path=Path(args.keil_path) if args.keil_path else None,
            vscode_cli_path=Path(args.vscode_cli_path) if args.vscode_cli_path else None,
            vscode_ext_dir=Path(args.vscode_ext_dir) if args.vscode_ext_dir else None,
            bridge_file=Path(args.bridge_file) if args.bridge_file else None,
            skills_dirs=[Path(p) for p in args.skills_dir],
            skills_configs=[Path(p) for p in args.skills_config],
            trusted_mcp_entries=args.trust_mcp_entry,
            probe_timeout=args.probe_timeout,
            bridge_max_age_hours=args.bridge_max_age_hours,
            allow_system_discovery=not args.no_system_discovery,
        )
    except (FileNotFoundError, ValueError) as exc:
        err = {
            "overallStatus": "UNKNOWN",
            "exitCode": EXIT_CODES["UNKNOWN"],
            "error": str(exc),
            "hardwareAccessed": False,
            "environmentModified": False,
        }
        if args.json:
            print(json.dumps(err, indent=2, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_CODES["UNKNOWN"]

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(_render_human_report(report), end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
