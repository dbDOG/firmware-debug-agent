# firmware-debug-agent

[English](README.md) | **简体中文**

[![Release](https://img.shields.io/badge/release-v1.0.0-2563eb.svg)](https://github.com/dbDOG/firmware-debug-agent/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-16a34a.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B%20%28stdlib%29-3776ab.svg)](https://www.python.org/downloads/)
[![Companion MCP](https://img.shields.io/badge/jlink--mcp-v0.8.0--fwdbg.2-4f46e5.svg)](https://github.com/dbDOG/jlink-mcp)

让 AI 编程助手参与嵌入式固件开发与调试。

Firmware Debug Agent 是一套面向 ARM Cortex-M 微控制器的 AI 辅助调试工具集。通过自然语言，你可以让 AI 协助分析工程、检查固件、执行烧录、查看串口日志，以及使用 GDB 进行断点调试和故障定位。

项目提供工程隔离、固件一致性校验和硬件操作授权机制，降低调试过程中误操作的风险。

## 你能用它做什么

完成配置后，可以直接用自然语言向 AI 编程助手下达调试任务：

- **无复位现场诊断**：*“先检查当前工程和工位配置，以不复位保留现场模式挂接 Cortex-M 目标板，读取内核与 Fault 寄存器并分析 HardFault 原因。”*
- **受控的编译 → 烧录 → 验证闭环**：*“校验最新生成的 ELF/HEX 镜像是否落在允许的 Flash 范围内且未触碰 Bootloader，烧录前向我确认，烧录后检查固件是否正常启动。”*
- **源码级 GDB 调试与外设查看**：*“对 `g_motor_state` 做一次短暂停检查，结合 SVD 解析外设寄存器，结束后安全退出并保持目标板运行。”*
- **串口日志与 SWD 联合排障（Full 版本）**：*“通过 Serial-Agent 抓取最近的串口日志，结合源码定位最后一条错误帧，必要时再通过 J-Link 读取故障寄存器。”*

## 系统架构

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-zh-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-zh-light.svg">
  <img alt="firmware-debug-agent 系统架构图：AI 编程助手宿主加载双独立 Skill 与 Python 脚本，并直接调用 dbDOG/jlink-mcp 与可选的 Serial-Agent MCP 服务" src="docs/assets/architecture-zh-light.svg" width="100%">
</picture>

- **双独立 MCP 直连，无中转网关**：AI 宿主加载本仓双独立 Skill（[`firmware-debug-workflow`](skills/firmware-debug-workflow/) 与 [`firmware-debug-gdb`](skills/firmware-debug-gdb/)）及 12 个纯标准库 Python 3 脚本，同时通过 `stdio` 直连 `dbDOG/jlink-mcp`（及可选的 `Serial-Agent MCP`）。
- **四大模块解耦**：编译、烧录、在线调试与串口通信彼此独立；不强制安装 Keil MDK，支持接入外部预编译的 `ELF`/`AXF`/`HEX`/`BIN` 产物。
- **三层配置与状态隔离**：工程配置入库共享；工位私有路径与带文件锁的会话记录保存在工程仓库之外的 `FIRMWARE_DEBUG_HOME`。

---

## 快速安装

### 1. 选择适合你的版本：Standard 与 Full

| 对比维度 | Standard 标准版（默认推荐） | Full 完全版（+ 串口诊断） |
| --- | --- | --- |
| **核心能力** | 工程分析、构建/预编译镜像门禁、J-Link 烧录、SWD/GDB 源码级调试、RTT、SVD 解析、崩溃定位 | 包含 Standard 全部能力 + **UART/USB CDC 串口日志、交互指令与可选 IDE 桥接** |
| **VS Code 依赖** | **不需要**（基于标准 MCP `stdio` 与 Skill 规范接入） | **需要**（VS Code `>=1.85.0` + `ranceowo.serialagent-vscode@1.2.1` + Bridge） |
| **Keil MDK 依赖** | **可选**（支持外部预编译 `ELF`/`HEX`/`BIN`） | **可选**（与 Standard 相同） |
| **必需 MCP 服务** | `dbDOG/jlink-mcp`（`0.8.0-fwdbg.2`，49 工具） | `dbDOG/jlink-mcp` + `Rance-OwO/Serial-Agent`（`69d1933`，14 工具） |

> **只克隆主仓库能做什么？** 仅具备 **Python 3.10+**（无需 MCP、VS Code、Keil 或硬件），即可运行离线工程发现、配置校验、Flash 边界检查、依赖审计、Skill 打包以及离线代码/日志分析。

### 2. 组件来源、兼容版本与官方下载

| 类别 | 组件 | 推荐 / 验证版本 | 官方下载 |
| --- | --- | --- | --- |
| **本仓自带** | 双 Skill、12 个 Python 3 脚本、模板与合成示例 | `v1.0.0` | [dbDOG/firmware-debug-agent](https://github.com/dbDOG/firmware-debug-agent) |
| **配套 Fork（Standard）** | `dbDOG/jlink-mcp`（49 工具，**必须源码构建**） | `v0.8.0-fwdbg.2` | [dbDOG/jlink-mcp](https://github.com/dbDOG/jlink-mcp) |
| **本机基础工具（Standard）** | Python 3 / Node.js & npm / SEGGER J-Link / Arm GNU GDB | Python `>=3.10`，Node `>=18`，J-Link `V7.x/V8.x`，GDB `>=12.0` | [Python](https://www.python.org/downloads/) · [Node.js](https://nodejs.org/en/download) · [SEGGER J-Link](https://www.segger.com/downloads/jlink/) · [Arm GNU Toolchain](https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads) |
| **串口扩展组件（仅 Full）** | VS Code + `Rance-OwO/Serial-Agent` MCP + VS Code 扩展 | VS Code `>=1.85.0`，commit `69d1933`，扩展 `1.2.1` | [VS Code](https://code.visualstudio.com/download) · [Serial-Agent `69d1933`](https://github.com/Rance-OwO/Serial-Agent/archive/69d19338ef1eface1efba3b879b65010380492fd.zip) · [VS Code 插件市场](https://marketplace.visualstudio.com/items?itemName=ranceowo.serialagent-vscode) |
| **可选工具链** | Keil MDK v5（`µVision / UV4.exe`） | Keil MDK v5（无需旧版 Keil 4） | [Keil MDK](https://www.keil.com/download/product/) |

<details>
<summary><strong>无需安装的上游组件与冲突避坑说明</strong></summary>

- **不要使用 `npx -y jlink-mcp`**：该命令会拉取上游 `Klievan/jlink-mcp`（`v0.8.0`，48 工具），缺少短 Halt 实验、安全 `DEMCR` 读改写、Windows MI 异步中断与显式 `exitPolicy`。
- **不要同时启用 `jlink-mcp/skills/embedded-debugging`**：配合本仓使用时仅注册 MCP 服务入口（`out/mcp/standalone.js`），避免与本仓双 Skill 冲突。
- **不要重复安装 `notnameuse/embedded-debug-skill`**（已吸收改造为本仓双 Skill），也不要同时启用 `zhinkgit/embeddedskills` 中功能重叠的 Skill（`workflow`、`jlink`、`keil`、`serial`）。
- **Full 版本注意**：不要把 `dist/index.js`（61 字节空桩）当作入口，也不要用 npm 上的 `@ranceowo/serial-agent-mcp@1.1.0`（仅 13 工具，缺少 `run_custom_command`）。完整说明见 [docs/dependencies.md](docs/dependencies.md)。

</details>

### 3. 安装与验证流程（按版本展开）

建议采用同级目录结构（所有命令均明确标注当前工作目录）：

```text
workspace/
├── firmware-debug-agent/   # v1.0.0
├── jlink-mcp/              # v0.8.0-fwdbg.2
└── Serial-Agent/           # 仅 Full 版本需要（commit 69d1933）
```

<details open>
<summary><strong>Standard 完整安装流程（默认推荐，不依赖 VS Code 与 Keil）</strong></summary>

**步骤 1 — 创建工作目录并按正式标签克隆双仓**（需联网；在你选定的**父目录**下执行，例如 `<YOUR_DEV_DIR>` 或 `~/dev`）：

```powershell
mkdir workspace
cd workspace
git clone --branch v1.0.0 https://github.com/dbDOG/firmware-debug-agent.git
git clone --branch v0.8.0-fwdbg.2 https://github.com/dbDOG/jlink-mcp.git
```

**步骤 2 — 进入主仓执行安装前环境预检与运行目录初始化**（从 `workspace/` 开始执行）：

```powershell
cd firmware-debug-agent

# 检查本机基础工具（Python、Node.js、SEGGER J-Link、Arm GNU GDB）
# 注：此时步骤 3 尚未构建 jlink-mcp，检查报告中 jlink-mcp 显示 MISSING 属正常现象
python -B scripts/check_dependencies.py --profile standard

# 在固件仓库外部初始化私有运行目录
# Windows PowerShell：
python -B scripts/init_environment.py --data-home "$env:USERPROFILE\.firmware-debug" --json
# macOS / Linux (Bash)：
# python3 -B scripts/init_environment.py --data-home "$HOME/.firmware-debug" --json
```

**步骤 3 — 从源码构建配套 `jlink-mcp`**（`npm ci` 需联网；从 `workspace/firmware-debug-agent/` 切换执行）：

```powershell
cd ../jlink-mcp
npm ci
npm run build
```

**步骤 4 — 打包并安装双 Skill 到 AI 宿主**（离线；从 `workspace/jlink-mcp/` 切回主仓执行）：

```powershell
cd ../firmware-debug-agent
python -B scripts/package_skills.py build-package --out dist/skills --json
python -B scripts/package_skills.py install --source dist/skills --dest "<YOUR_AGENT_SKILLS_DIR>" --json
python -B scripts/package_skills.py verify --dest "<YOUR_AGENT_SKILLS_DIR>" --json
```

**步骤 5 — 在 AI 宿主中注册 `jlink-mcp` 服务**：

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
    }
  }
}
```

**需要按本机环境替换的占位符**：

| 占位符 | 说明与示例 |
| --- | --- |
| `<YOUR_AGENT_SKILLS_DIR>` | AI 宿主读取 Skill 的目录（例如工作区 `.agents/skills` 或宿主全局 Skill 目录） |
| `<PATH_TO_WORKSPACE>` | 上述 `workspace` 目录的绝对路径（JSON 中建议使用 `/` 或转义 `\\`） |
| `<SEGGER_JLINK_DIR>` | SEGGER J-Link 安装目录（包含 `JLinkGDBServerCL`） |
| `<ARM_GNU_TOOLCHAIN_DIR>` | Arm GNU Toolchain 安装根目录（Linux/macOS 去掉 `.exe`） |
| `<MCP_CONFIG_JSON>` | AI 宿主的 MCP 配置文件绝对路径 |

**步骤 6 — Standard 安装后最终验证**（在 `workspace/firmware-debug-agent/` 目录下执行）：

```powershell
# 1. 静态依赖复检（Standard 配置下应输出 PASS，退出码 0）
#    若 SEGGER J-Link 或 Arm GNU GDB 未加入系统 PATH，请补充 --station "<STATION_JSON>" 或 --jlink-dir / --gdb-path
python -B scripts/check_dependencies.py --profile standard --jlink-mcp-path "../jlink-mcp"

# 2. 运行时 MCP 契约探针（验证版本号 0.8.0-fwdbg.2 与 49 个工具就绪）
python -B scripts/check_dependencies.py --profile standard --runtime-probe --mcp-config "<MCP_CONFIG_JSON>" --trust-mcp-entry jlink-mcp
```

重启或刷新 AI 宿主后，先用不触碰硬件的指令确认双 Skill 已发现：

> *“列出你当前已加载的 firmware-debug Skill，并说明它们各自的适用场景。不要调用任何 MCP 工具，也不要操作硬件。”*

</details>

<details>
<summary><strong>Full 增量安装流程（在 Standard 基础上增加串口诊断与 VS Code Bridge）</strong></summary>

完成上述 **Standard 步骤 1–6** 后，如需 UART / USB CDC 串口日志抓取、交互指令或 VS Code 桥接能力，按以下增量步骤添加 4 项组件：**Visual Studio Code (`>=1.85.0`)**、上游 **`Rance-OwO/Serial-Agent`（commit `69d19338ef1eface1efba3b879b65010380492fd`）14 工具 MCP 服务**、**`ranceowo.serialagent-vscode@1.2.1` 扩展**与扩展管理的本地 **Bridge（`~/.serialagent/bridge.json`）**。

**增量步骤 1 — 获取指定提交的 `Serial-Agent` 源码**（需联网；从 `workspace/firmware-debug-agent/` 切回 `workspace/` 执行）：

```powershell
cd ..
git clone https://github.com/Rance-OwO/Serial-Agent.git
cd Serial-Agent
git checkout 69d19338ef1eface1efba3b879b65010380492fd
```

> 也可直接下载 [commit `69d1933` 官方源码压缩包](https://github.com/Rance-OwO/Serial-Agent/archive/69d19338ef1eface1efba3b879b65010380492fd.zip) 并解压至 `workspace/Serial-Agent/`。

**增量步骤 2 — 构建 14 工具 MCP 入口**（需联网；在 `workspace/Serial-Agent/` 目录下执行）：

```powershell
npm ci
npm run build --workspace=packages/serialagent-mcp
```

构建完成后，验证真实入口文件已生成于：
`workspace/Serial-Agent/packages/serialagent-mcp/dist/serial-agent-mcp-1.1.0.js`
（**切勿使用 61 字节空桩 `dist/index.js`**，也不要用仅含 13 工具的 npm 包 `@ranceowo/serial-agent-mcp@1.1.0`）。

**增量步骤 3 — 安装并激活 VS Code 扩展与本地 Bridge**：

1. 安装 **Visual Studio Code（`>=1.85.0`）**，然后安装推荐版本扩展：
   ```powershell
   code --install-extension ranceowo.serialagent-vscode@1.2.1
   ```
   （或通过 [VS Code 插件市场](https://marketplace.visualstudio.com/items?itemName=ranceowo.serialagent-vscode) 安装 `1.2.1`。）
2. 启动 VS Code 并打开/激活 **Serial Agent** 扩展面板，让扩展自动拉起本地 Bridge 并写入 `~/.serialagent/bridge.json`。
3. **不要直接打印 `bridge.json` 文件原文**（内含本地认证 Token）；由下方步骤 5 的 `check_dependencies.py` 自动执行脱敏检查。

**增量步骤 4 — 在 AI 宿主 MCP 配置中追加 `serial-agent`**：

在 `mcpServers` 中保留已有 `jlink-mcp`，追加以下条目（将 `<PATH_TO_WORKSPACE>` 替换为实际路径）：

```json
{
  "mcpServers": {
    "jlink-mcp": { "...": "保留 Standard 配置" },
    "serial-agent": {
      "command": "node",
      "args": ["<PATH_TO_WORKSPACE>/Serial-Agent/packages/serialagent-mcp/dist/serial-agent-mcp-1.1.0.js"]
    }
  }
}
```

**增量步骤 5 — `--profile full` 最终验证**（从 `workspace/Serial-Agent/` 切回主仓执行）：

```powershell
cd ../firmware-debug-agent

# 1. 静态检查 Full 全部组件（自动只读核验扩展版本 1.2.1 与脱敏 Bridge 状态）
python -B scripts/check_dependencies.py --profile full --jlink-mcp-path "../jlink-mcp" --serial-agent-mcp-path "../Serial-Agent/packages/serialagent-mcp/dist/serial-agent-mcp-1.1.0.js"

# 2. 运行时双 MCP 契约探针（验证 jlink-mcp 49 工具 + serial-agent 14 工具）
python -B scripts/check_dependencies.py --profile full --runtime-probe --mcp-config "<MCP_CONFIG_JSON>" --trust-mcp-entry jlink-mcp --trust-mcp-entry serial-agent
```

> 注：若你的 MCP 配置中键名为 `serialagent`，请将 `--trust-mcp-entry serial-agent` 改为 `--trust-mcp-entry serialagent`。`Rance-OwO/Serial-Agent` 提交 `69d1933` 的 `package.json` 版本为 `1.1.0` 而 MCP `initialize` 返回 `1.0.1`，属上游已知元数据现象，探针会直接校验 14 个工具契约。

</details>

更多细节（无 Keil 外部预编译产物接入、卸载步骤与配置说明）请参阅 [docs/installation.md](docs/installation.md) 与 [docs/dependencies.md](docs/dependencies.md)。

---

## 第一次调试

1. **可选：先离线体验合成示例工程（无需硬件）**（在 `workspace/firmware-debug-agent/` 目录下执行）：

   ```powershell
   python -B scripts/validate_configs.py --project "examples/generic-cm4-demo/debug/targets/rev-a-app.json" --station "examples/generic-cm4-demo/station.demo.json" --json
   ```
2. **创建实际工程与工位配置**：按 [docs/configuration.md](docs/configuration.md) 在固件工程内建立 `debug/project.json`，并在 `FIRMWARE_DEBUG_HOME/stations/` 下填写本机工位配置。
3. **无复位保留现场诊断示例**（连接 J-Link SWD 并**隔离高危外部负载**后）：
   > *“先对当前工程和工位执行前置检查。以不复位保留现场模式挂接 MCU，读取内核和故障寄存器，检查完毕后安全断开并保持目标板运行。”*

> **重要提示（无复位 Attach 并非完全无侵入）**：即使不执行芯片复位，SWD/GDB 挂接（`Preserve Attach`）仍会**暂停 CPU 执行、修改调试控制寄存器并中断实时外设/通信与控制环路**（例如 USB、PWM、看门狗）。操作前务必确认目标处于安全测试条件。

更多完整示例（Keil 构建闭环、无 Keil 外部预编译 ELF/HEX/BIN 接入、源码级 GDB 会话）见 [docs/usage.md](docs/usage.md) 与 [docs/examples.md](docs/examples.md)。

---

## 安全边界与兼容范围

- **Skill 是规范而非硬件锁**：`SKILL.md` 与 Python 门禁脚本可以显著降低误操作风险，但无法在 AI 宿主开启无限制自动批准时物理拦截底层 MCP 工具调用（`flash`、`erase`、`write_memory`、`reset`、`halt`）。涉及写入、擦除或复位的工具请始终保留人工确认。
- **物理负载隔离**：暂停或复位 MCU 会冻结 PWM、看门狗与闭环控制。挂接调试器前，务必先隔离电机、加热器、高压功率级等高危负载。
- **诚实的恢复边界**：有序退出流程与安全 `DEMCR` 读改写能够降低目标板挂死风险，但无法保证所有 MCU 在任意硬件或固件状态下都能自动安全恢复。
- **宿主与硬件验证范围**：项目基于标准 MCP（`stdio`）与 Markdown Skill 规范设计，但**兼容 MCP 协议不等于所有 AI 宿主均已完成实测**。目前真实 AI 路由与 Skill 发现仅在 **Antigravity CLI**（隔离 Mock MCP 环境）完成验证，核心实板验证完成于单一 **Windows + ARM Cortex-M4 + SEGGER J-Link SWD** 参考平台；其他 AI 宿主（如 Claude Code、Codex、Cursor）、其他 MCU/探针与 Linux/macOS 实板环境尚未完成端到端验收，详见 [docs/verification-matrix.md](docs/verification-matrix.md) 与 [docs/safety.md](docs/safety.md)。

---

## 详细文档导航

| 文档 | 内容说明 |
| --- | --- |
| [docs/quick-start.md](docs/quick-start.md) | 从源码获取到首次调试的分步指南 |
| [docs/installation.md](docs/installation.md) | 完整环境安装、MCP 注册模板与卸载步骤 |
| [docs/dependencies.md](docs/dependencies.md) | Standard / Full 依赖基线、官方下载链接、退出码与冲突处理 |
| [docs/configuration.md](docs/configuration.md) | Project / Station / Session 三层配置字段说明 |
| [docs/usage.md](docs/usage.md) | 日常排障工作流、Keil 构建与无 Keil 外部预编译产物接入 |
| [docs/architecture.md](docs/architecture.md) | 系统拓扑、`L0`–`L3` 任务分级、状态机与各层安全边界 |
| [docs/safety.md](docs/safety.md) | 硬件安全模型、确认门禁与异常恢复策略 |
| [docs/mcp-compatibility.md](docs/mcp-compatibility.md) | 上游与配套 Fork 的 MCP 契约对照（`v0.8.0` vs `0.8.0-fwdbg.2`） |
| [docs/verification-matrix.md](docs/verification-matrix.md) | 离线验证与单一参考平台实板验证证据清单 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 常见环境、探针、GDB 与串口故障排查 |
| [docs/examples.md](docs/examples.md) | 带注释的自然语言调试示例 |
| [docs/case-study-dwt-demcr-conflict.md](docs/case-study-dwt-demcr-conflict.md) | Cortex-M 安全 `DEMCR` 读改写工程案例 |

---

## 上游项目与致谢

本项目基于并集成了以下开源项目的工作：[Klievan/jlink-mcp](https://github.com/Klievan/jlink-mcp)、[Rance-OwO/Serial-Agent](https://github.com/Rance-OwO/Serial-Agent)、[notnameuse/embedded-debug-skill](https://github.com/notnameuse/embedded-debug-skill) 与 [zhinkgit/embeddedskills](https://github.com/zhinkgit/embeddedskills)。

完整的署名、许可证声明与项目渊源请参阅 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 [docs/project-origins.md](docs/project-origins.md)。

---

## 反馈、贡献与许可证

- **问题反馈与功能建议**：欢迎提交 [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues)。
- **安全与硬件风险缺陷**：提交前请先阅读 [SECURITY.md](SECURITY.md)。
- **参与贡献**：架构边界与贡献者本地检查命令见 [CONTRIBUTING.md](CONTRIBUTING.md)。
- **开源协议**：基于 [MIT License](LICENSE) 发布（`Copyright (c) 2026 dbDOG`）。
