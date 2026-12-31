# Firmware Debug Agent

[English](README.md) | **简体中文**

面向 MCU 固件开发的配置驱动、硬件安全优先的 AI 编程助手调试工作流与离线校验工具集。

`firmware-debug-agent` 将两个同级 Agent Skill（[`firmware-debug-workflow`](skills/firmware-debug-workflow/) 与 [`firmware-debug-gdb`](skills/firmware-debug-gdb/)）、12 个零依赖 Python 3 离线预检脚本，与两个独立的 MCP 服务（`Serial Agent MCP` 和 `J-Link MCP`）组合在一起。它帮助 AI 助手理解真实的 MCU 工程与目标板，完成串口日志诊断、烧录前镜像安全校验、源码级 GDB 调试、故障现场保留与有序退出，从而降低误烧录、误复位或破坏芯片调试状态的风险——但需明确，软件工作流无法保证所有目标设备在任意软硬件环境下都可安全恢复。

> **正式发布状态（`1.0.0`）** — 面向 GitHub 的纯源码双仓库正式版（计划仓库地址：`https://github.com/dbDOG/firmware-debug-agent` 与 `https://github.com/dbDOG/jlink-mcp`）。
> - **分发与反馈**：仅通过 GitHub 发布源码（不发布 npm 包、MCP Registry 或预编译二进制）。普通问题请使用 [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues)；安全漏洞请使用 GitHub **Private Vulnerability Reporting**（需仓库创建后启用）。不公开个人邮箱。
> - **配套 Fork 说明**：请将配套 Fork 仓库 `jlink-mcp`（`0.8.0-fwdbg.2`，49 个工具）克隆至同级目录并从源码构建。**不要**使用 `npx -y jlink-mcp` 作为本 Fork 的安装方式（该命令会拉取上游 `v0.8.0` 的 48 工具版）。

---

## 为什么需要这个项目

让 AI 助手直接调用原始调试探针或串口 MCP 时，在真实嵌入式硬件上很容易出现以下问题：

- **烧错固件或加载错符号**：把 Bootloader 工程误烧到 App 分区，或用与板端运行版本不一致的 `.axf`/`.elf` 进行源码定位。
- **破坏故障现场**：在读取 RAM / 故障寄存器之前先触发了 `reset` 或无差别 `halt`。
- **退出策略不安全**：断开调试时遗留硬件断点、无条件写 `DEMCR = 0`（导致依赖 `DWT->CYCCNT` 的固件卡死），或在 Windows 上用 `SIGINT` 直接终止 GDB 进程。
- **超时后盲目重试**：把通信超时或 TCP 断连误报为“CPU 已暂停”，或在目标状态不明时继续执行写操作。

`firmware-debug-agent` 在 AI 宿主与硬件 MCP 之间提供明确的工作流、配置隔离和离线安全门禁层，不引入额外的中转网关 MCP。

## 整体架构

```mermaid
flowchart TB
    Dev["嵌入式开发者<br/>(自然语言指令)"] --> Host["AI 编程助手宿主<br/>(Claude Code / Codex / Cursor / Antigravity)"]

    subgraph Repo1["firmware-debug-agent (本仓库)"]
        direction TB
        W["Skill: firmware-debug-workflow<br/>综合排障 / 证据路由 / Build-Flash-Verify"]
        G["Skill: firmware-debug-gdb<br/>源码级 GDB (Probe Test / Preserve Attach / Launch)"]
        Py["12 个 Python 3 离线脚本 (纯标准库)<br/>工程发现 / Keil 构建 / ELF·HEX·BIN 门禁 / 依赖检查 / 会话锁"]
        Cfg["三层配置与状态<br/>Project (入库) / Station (本机私有) / Session (文件锁审计)"]
    end

    Host --> W
    Host --> G
    W --> Py
    G --> Py
    Py --> Cfg

    subgraph MCP["两个独立 MCP 服务 (无中转网关)"]
        SA["Serial Agent MCP<br/>(上游原版: Rance-OwO/Serial-Agent)<br/>UART 日志 / 命令收发 / 可选 Keil 桥接"]
        JL["J-Link MCP Fork 0.8.0-fwdbg.2<br/>(配套仓库, 49 工具)<br/>SWD / GDB MI / SVD / RTT / 短 Halt / DEMCR 保护"]
    end

    Host -->|stdio / MCP| SA
    Host -->|stdio / MCP| JL

    subgraph Local["本机外部工具链 (用户自装, 不打包入库)"]
        UV4["Keil MDK (µVision / UV4.exe)<br/>可选工具链 + IDE Bridge"]
        GDB["Arm GNU GDB (arm-none-eabi-gdb)"]
        SEGGER["SEGGER J-Link + JLinkGDBServerCL"]
    end

    HW["目标 MCU 开发板<br/>(SWD + UART / USB CDC)"]

    SA --> UV4
    JL --> GDB
    JL --> SEGGER
    Py -.->|离线 DWARF 校验| GDB
    Py -.->|受控 CLI 构建| UV4
    SEGGER -->|SWD| HW
    UV4 -.->|UART / USB CDC| HW
    SA -->|UART / USB CDC| HW
```

完整组件职责、数据流、状态机以及 Skill / 脚本 / MCP 各自的安全边界说明，请参阅 [docs/architecture.md](docs/architecture.md)。

## 相比直接调用原始 MCP 增加了什么

| 能力维度 | 仅调用原始 MCP | 使用 `firmware-debug-agent` + 配套 Fork |
| --- | --- | --- |
| 工程与多变体隔离 | 依赖人工口头提醒路径与 Target | 显式绑定 `debug/targets/<profile>.json`，拒绝模糊多配置回退 |
| 烧录前镜像安全 | 依赖 AI 自觉遵守 Prompt | 离线校验 ELF32/Intel HEX/BIN 加载地址、SHA-256 与 Bootloader 保护区 |
| 符号一致性 | 默认相信加载的 ELF 与板端一致 | 三层符号信任分级（`UNTRUSTED` / `PARTIALLY_VERIFIED` / `TRUSTED`） |
| Cortex-M 退出保护 | 存在 `DEMCR = 0` 或 `$vKill` 风险 | 安全 `DEMCR` 读改写（保留 `TRCENA` / `DWT->CYCCNT`）与显式 `exitPolicy` |
| Windows GDB 中断 | `SIGINT` 易直接杀死 GDB 进程 | 保持同一 GDB PID 与 TCP 连接的 MI `-exec-interrupt` 异步中断 |
| 超时与异常状态 | 容易误判后继续重试 | 将 `TIMEOUT` 视为 `UNKNOWN`，冻结写/烧录操作直到被动证据确认 |
| 串口资源管理 | 容易遗留占用的串口连接 | 明确 `user-owned` 与 `agent-temporary` 所有权及异常清理规范 |

## 双仓库同级目录结构

请将两个仓库克隆至同一个工作目录的同级位置：

```text
workspace/
├── firmware-debug-agent/   # 本仓库 (1.0.0)：双 Skill、12 个 Python 脚本、配置模板、示例、测试与文档
└── jlink-mcp/              # 配套 Fork (0.8.0-fwdbg.2，49 工具)：基于 Klievan/jlink-mcp 的纯源码 MIT Fork
```

两种安装方案（完整矩阵见 [docs/dependencies.md](docs/dependencies.md)）：
- **Standard 标准版（不依赖 VS Code 与 Keil）**：`firmware-debug-agent` + 双 Skill + `jlink-mcp` Fork（`0.8.0-fwdbg.2`，49 工具）+ Python 3.10+ + Node.js/npm + SEGGER J-Link + Arm GNU GDB。`Keil MDK (µVision / UV4.exe)` 为可选工具链（未安装时显示 `OPTIONAL / NOT_INSTALLED`，不影响 `PASS`）。
- **Full 完全版（不强制依赖 Keil）**：包含 Standard 全部组件，另需 VS Code（`>=1.85.0`）、上游原版 **`Rance-OwO/Serial-Agent`**（Commit `69d1933`，14 工具，入口 `dist/serial-agent-mcp-1.1.0.js`；注：上游 `package.json` 为 `1.1.0` 而 `initialize` 返回 `1.0.1`）、`ranceowo.serialagent-vscode@1.2.1` 及 Bridge。
- **四模块解耦说明**：编译、烧录、在线调试、串口通信相互解耦；若已有其他 IDE/工具链生成的合法 ELF/AXF 与 BIN/HEX，可通过 `session_record.py record-prebuilt` 登记后直接配合 `J-Link MCP` 调试或烧录，无需安装 Keil（`UV4.exe` 是 Keil MDK 5 官方命令行程序名，并非要求 Keil 4；项目未内置 GCC/CMake/EIDE 自动构建引擎）。

## 快速开始（获取源码后的离线预检）

`scripts/` 仅依赖 **Python 3.10+** 标准库（零 `pip` 依赖）。以下命令在 `workspace/firmware-debug-agent/` 目录下执行，采用单行写法，兼容 **Windows PowerShell** 与 **Bash**。完整 8 步闭环安装（含宿主 Skill 安装与 MCP 源码构建）请参阅 [docs/quick-start.md](docs/quick-start.md) 与 [docs/installation.md](docs/installation.md)。

```powershell
# 1. 只读预览运行目录初始化（零写入）
python -B scripts/init_environment.py --data-home "<DATA_DIR>" --dry-run --json

# 2. 校验合成 Cortex-M4 示例工程配置
python -B scripts/validate_configs.py --project "examples/generic-cm4-demo/debug/targets/rev-a-app.json" --station "examples/generic-cm4-demo/station.demo.json" --json

# 3. 构建并校验独立普通文件 Skill 安装包（默认版本：1.0.0）
python -B scripts/package_skills.py build-package --out dist/skills --json
python -B scripts/package_skills.py verify --dest dist/skills --json

# 4. 运行离线依赖兼容性检查（Standard 标准版，只读零硬件）
python -B scripts/check_dependencies.py --profile standard --json

# 5. 运行离线单元测试套件
python -B -m unittest discover -s tests -v
```

> **注册 `jlink-mcp` 时的关键提示**：请仅注册编译后的 MCP 服务（`out/mcp/standalone.js`）。与 `firmware-debug-agent` 配合使用时，**不要**同时启用 Fork 自带的 `skills/embedded-debugging` Skill，以避免路由冲突。

## 自然语言使用示例

- **只看串口日志（不动 SWD）**：“检查最近的 UART 日志里有没有看门狗复位或 CRC 错误，不要连接 J-Link 或复位板子。”
- **不复位保留故障现场**：“在不复位的前提下 attach 目标板，读取 CFSR/HFSR/BFAR 和异常栈 PC/LR，先汇报状态，不要自行恢复运行。”
- **源码级调试**：“先做符号校验，在 `app_tick` 下硬件断点，查看局部变量并单步一次，最后以 `leave-running` 安全断开。”
- **烧录前离线预检**：“对 `rev-a-app.json` 做 Flash 镜像安全检查，确认不会覆盖 Bootloader 区域。”

更多端到端场景请参阅 [docs/examples.md](docs/examples.md)。

## 安全边界与验证范围

**自然语言 Skill 不是硬件锁。** 本工具集与配套 Fork 能够降低嵌入式调试操作风险，但不能保证所有目标设备在任意软硬件环境下都可安全恢复。在真实硬件上执行 Halt、Reset、Flash 或 Erase 前，必须结合宿主的执行审批机制与物理负载隔离（电机、加热器、功率级等）。详见 [docs/safety.md](docs/safety.md) 与 [SECURITY.md](SECURITY.md)。

当前验证状态摘要（完整明细见 [docs/verification-matrix.md](docs/verification-matrix.md)）：

- **离线自动化测试（`[离线验证通过]`）**：`firmware-debug-agent` 单元测试（`128/128`）、`jlink-mcp` 单元测试（`408/408`）、Windows GNU GDB 回环 RSP 集成测试（`14/14`）、MCP 工具契约（`49/49`）、打包与跨项目隔离。
- **自然语言路由复验（`[Mock MCP]`）**：通过 Antigravity CLI 与真实 AI 模型搭配隔离 Recording Mock MCP 完成 `18/18` 定向复验（**非** 18 项真实硬件测试）。
- **实板验证范围（`[单一参考平台已实测]`）**：仅覆盖**单一** Windows 环境、**一款** ARM Cortex-M4 MCU 与**一套** J-Link SWD 调试环境（历史实测内部构建 `0.8.0-local.2-rc.1`，含 `gdb_short_halt_experiment`、`DEMCR.TRCENA` 保护、`hbreak`/`next`/`step`/变量/调用栈、Windows MI 异步中断、USB CDC 联合调试与 `leave-running`）。
- **尚未真机验证（`[未真机验证]`）**：第二款 MCU 实板移植、Linux/macOS 真机调试、`exitPolicy: "reset"` 实板验证、跨进程原子探针互斥、其他模型家族/宿主兼容性，以及重新构建的 `0.8.0-fwdbg.2` 产物的直接实板复测。

## 文档导航

| 文档 | 说明 |
| --- | --- |
| [docs/quick-start.md](docs/quick-start.md) | 完整 8 步上手流程（离线体验 + Skill 安装 + MCP 构建） |
| [docs/architecture.md](docs/architecture.md) | Mermaid 架构图、双 Skill/双 MCP 职责与三层配置 |
| [docs/installation.md](docs/installation.md) | 依赖矩阵、`jlink-mcp` 源码构建、各宿主 MCP JSON 模板与卸载步骤 |
| [docs/dependencies.md](docs/dependencies.md) | Standard / Full 安装矩阵、推荐版本、下载地址与 `check_dependencies.py` |
| [docs/configuration.md](docs/configuration.md) | `project.json`、`station.json`、`session-record.json` 字段手册 |
| [docs/usage.md](docs/usage.md) | `L0`–`L3` 任务分级、常用 CLI 命令与闭环流程 |
| [docs/examples.md](docs/examples.md) | 自然语言交互示例与预期行为 |
| [docs/safety.md](docs/safety.md) | 纵深安全门禁、物理隔离与 `UNKNOWN` 恢复 |
| [docs/mcp-compatibility.md](docs/mcp-compatibility.md) | 上游 `v0.8.0`、Fork `0.8.0-fwdbg.2` 与 `Serial Agent` 差异矩阵 |
| [docs/verification-matrix.md](docs/verification-matrix.md) | 离线测试、Mock 路由、实板范围与未验证边界 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 常见错误码排障（`MISSING_GDB`、`PORT_OCCUPIED`、`DEMCR` 等） |
| [docs/project-origins.md](docs/project-origins.md) | 项目起源、上游关系划分与本项目新增内容（What We Added） |
| [docs/case-study-dwt-demcr-conflict.md](docs/case-study-dwt-demcr-conflict.md) | Cortex-M `DEMCR.TRCENA` / `DWT->CYCCNT` 冲突深度案例 |
| [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md) | 致谢 |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | 第三方完整 MIT 许可证全文与工具链声明 |

## 许可证与反馈渠道

- 本仓库原创内容采用 **MIT** 许可证（[LICENSE](LICENSE)，`Copyright (c) 2026 dbDOG`）。
- 问题反馈与功能建议：请使用 [GitHub Issues](https://github.com/dbDOG/firmware-debug-agent/issues)（不公开个人邮箱）。
- 安全漏洞报告：请使用 GitHub **Private Vulnerability Reporting**（详见 [SECURITY.md](SECURITY.md)；需仓库创建后启用）。
- 上游项目保留其原始版权与 MIT 许可证，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
