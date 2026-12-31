# Domain Diagnostic Playbooks & Decision Matrix

Preserved domain methodologies adapted from `notnameuse/embedded-debug-skill` (`001a30c`, MIT)
for cross-MCU ARM Cortex-M and RTOS/bare-metal targets. Concrete RTOS/architecture
references (`FreeRTOS`, `Cortex-M`, `D-Cache`, `DMA`, `DWT->CYCCNT`) serve as common
examples rather than binding the workflow to a single MCU family.

---

## 1. RTOS / Scheduling Checks (Example: FreeRTOS)

### 1.1 Task States & Priorities
Inspect: `Running`, `Ready`, `Blocked`, `Suspended`, `Deleted`, priority levels,
Stack High Water Mark, and runtime statistics (if already enabled in project):
- Example APIs: `uxTaskGetStackHighWaterMark(taskHandle)`, `uxTaskGetSystemState(...)`, `vTaskGetInfo(...)`.
- Prefer existing telemetry or non-reset GDB symbol reads over injecting invasive stats code first.

### 1.2 Stack Overflow
Check `uxTaskGetStackHighWaterMark`, large local arrays on task stacks, deep call
chains, floating-point `printf`/`sprintf`, recursion, shared ISR main stack (`MSP`),
and stack overflow hooks. If **multiple tasks corrupt simultaneously**, suspect
systemic memory corruption (DMA/heap/pointer overrun) rather than individual task logic.

### 1.3 Heap Health
When dynamic allocation is used (`xPortGetFreeHeapSize`, `xPortGetMinimumEverFreeHeapSize`):
track current vs historical minimum heap, allocation failures, fragmentation, and monotonic leaks.

### 1.4 Queue / Semaphore / Mutex & Deadlocks
Verify queue fullness/emptiness streaks, producer/consumer matching, block timeouts,
unreleased Mutexes, inconsistent lock acquisition ordering, and invalid non-`FromISR`
calls inside ISRs (`xQueueSendFromISR`, `xSemaphoreGiveFromISR`, `vTaskNotifyGiveFromISR`,
`portYIELD_FROM_ISR`, NVIC priority vs `configMAX_SYSCALL_INTERRUPT_PRIORITY`).
When high-priority tasks wait on a Mutex held by a low-priority task while medium-priority
tasks starve it, diagnose **Priority Inversion** and verify priority inheritance.

---

## 2. Hardware Faults (`HardFault` / `BusFault` / `UsageFault` / `MemManage`)

1. **First Priority — Preserve Context**: Verify fault-scene continuity, do NOT reset or reflash!
   Follow `firmware-debug-gdb` `Preserve Attach` (`gdb_server_start` -> `gdb_connect` before non-GDB reads)
   to capture: `PC`, `LR`, `SP` (`MSP`/`PSP`), `xPSR`, `R0–R3`, `R12`, `HFSR`, `CFSR`, `MMFAR`, `BFAR`.
2. **Decode `CFSR` Bits**:
   - MemManage: `IACCVIOL`, `DACCVIOL`
   - BusFault: `PRECISERR`, `IMPRECISERR`
   - UsageFault: `UNDEFINSTR`, `INVSTATE`, `INVPC`, `UNALIGNED`, `DIVBYZERO`, `NOCP`
3. **PC-to-Source Mapping & Interpretation**:
   - Verify active ELF `SHA256` matches board image; inspect `PC & ~1`, `LR`, and caller stack.
   - `PC` inside valid Flash text -> trace call path & fault type.
   - `PC` odd/invalid/outside Flash -> inspect function pointers, stack corruption, or clobbered saved `LR`/`PC`.

---

## 3. Memory Corruption & Watchpoints (7-Step Check)

When a variable mutates unexpectedly, do not just print its value:
1. Resolve exact variable memory address via matched ELF symbols.
2. Inspect adjacent globals, structs, and buffers in `.bss`/`.data`/heap.
3. If hardware watchpoint is needed, hand off to `firmware-debug-gdb` (`DWT` comparators are
   chip-dependent and scarce — track usage and delete cleanly on exit; never fabricate fixed slot counts).
4. Check DMA peripheral/memory target ranges and buffer sizes.
5. Audit array indices and `memcpy`/`memset`/`strcpy` lengths.
6. Check concurrent non-atomic ISR + Task access.
7. Check lifetime (freed heap blocks, expired stack pointers).

---

## 4. DMA & Cached MCU Coherency

### 4.1 DMA Pipeline Checklist
`Stream/Channel -> Peripheral Addr -> Memory Addr -> Data Width -> Transfer Count -> Increment -> Circular/Normal -> NDTR -> TC/HT/TE Flags`
Always verify: buffer byte length vs item count, DMA overrun boundaries, buffer lifetime
covering entire transfer, duplicate ISR clearing/handling, DMA/CPU concurrent writes, and Cache state.

### 4.2 Cached Cortex-M Cores (Example: Cortex-M7 D-Cache / MPU)
When DMA reads stale data or CPU misses updates on a cached MCU:
- Check `D-Cache` Clean (before TX) / Invalidate (before reading RX) aligned to cache line size,
  DMA-accessible SRAM bus matrices, and `MPU` non-cacheable / write-through memory regions.
- Never globally disable Cache without profiling/proof.

---

## 5. Bus & Protocol Peripherals

- **UART / UART+DMA**: `Config -> Registers -> TX/RX Signal -> DMA NDTR -> RingBuffer Indices -> ISR Flags (Overrun/Framing/Noise) -> RX/TX Task -> Protocol Parser`.
- **I2C (Wrong Device ID / Register Value)**: Separate `Software Intended Address -> Physical Bus Address -> START -> R/W -> ACK/NACK -> Reg Addr -> Repeated START -> Data -> STOP -> Software Parse`. Compare driver logs vs actual waveform (ask user to measure if needed).
- **SPI**: Check `CPOL`/`CPHA`, `CS` hold/setup timing across the full transaction, `SCK` rate, bit order, frame width, DMA count, and RX/TX buffer alignment — clock edges alone do not prove SPI works.
- **CAN / USB**: Compare `App Frame -> Driver TX -> Bus Waveform/Frame -> Peer ACK/Reply -> Driver RX -> Parser`. Isolate divergence between software logs and physical wire traffic, and verify whether a post-Halt communication stall is peripheral-only or caused by a global main-loop/scheduler lockup.

---

## 6. Real-Time Timing, Debugger `DWT` Conflicts & Logging Discipline

- **Timing Tools**: GPIO toggle + scope/logic analyzer, Cortex-M `DWT->CYCCNT` (always convert
  cycles using exact configured `SystemCoreClock`, never treat cycles as microseconds!),
  RTOS Runtime Stats, ISR duration, critical-section hold time.
- **Debugger / Firmware `DEMCR.TRCENA` & `DWT->CYCCNT` Conflict Check**:
  - Firmware that implements microsecond delays or profiling via `DWT->CYCCNT` shares `DEMCR.TRCENA`
    (`0xE000EDFC` bit 24) and `DWT_CTRL.CYCCNTENA` (`0xE0001000` bit 0) with SWD debuggers.
  - If an unpatched debugger clears `DEMCR = 0` during detach, `DWT->CYCCNT` stops incrementing and
    any unbounded delay loop (`while ((DWT->CYCCNT - start) < ticks) {}`) freezes the entire cooperative
    scheduler after resume — mimicking a peripheral/USB stall while `CFSR`/`HFSR` remain `0`.
  - Always check heartbeat indicators / `PC` / `DEMCR` / `DWT_CTRL` when a target hangs right after
    debugger detach, verify safe RMW cleanup (`demcrState.trcenaPreserved == true` in `jlink-mcp 0.8.0-fwdbg.2`),
    and remember SEGGER `InitTarget()` can re-set `DEMCR` during a follow-up attach.
- **Structured Logging**: `ERROR > WARN > INFO > DEBUG` with `timestamp`, `module`, `event`,
  `error_code`, and key parameters. Avoid blocking `printf` in ISRs or tight loops; explicitly
  note **observer effect** if diagnostic prints shift timing of an intermittent bug.

---

## 7. Twelve-Scenario Initial Routing Decision Table

| Symptom | First Evidence Priority | Second Priority |
| --- | --- | --- |
| HardFault | Preserve `PC`/`LR`/`SP`/`CFSR`/`HFSR` via `Preserve Attach` (no reset) | Task / Stack / Memory bounds |
| Task Stall / Post-Detach Hang | Heartbeat/runtime check + non-reset `Preserve Attach` (`PC`, task state, `DEMCR`/`DWT_CTRL`) | Mutex / Queue / Unbounded `CYCCNT` wait / ISR starvation |
| Intermittent Crash | Preserve Fault context & tail logs before rebooting | Stack high-water / Heap floor / Race |
| I2C Wrong ID | Bus waveform + ACK state (user instrument check if needed) | Address shift / Buffer / Endianness |
| UART Garbled Data | Baud/framing registers + physical RX/TX signal | Clock tree / DMA config / RingBuffer |
| UART Intermittent Drop | Hardware Overrun/Framing flags + DMA `NDTR` / ISR | RingBuffer indices / RX Task latency |
| SPI Read Mismatch | `CPOL`/`CPHA`/`CS` framing timing | `SCK` limit / Data width / DMA |
| CAN/Bus Failure | Actual bus frames & error counters | Transceiver / Driver / Filter config |
| DMA Stale / Wrong Data | `NDTR` / Source & Dest addresses / Length | D-Cache `Clean`/`Invalidate` / MPU |
| High-Load Failure | CPU runtime stats / Task timing (`CYCCNT`) | ISR duration / Critical sections |
| Shrinking Heap | Current + min-ever free heap (`xPortGetMinimumEverFreeHeapSize`) | Leak source / Fragmentation |
| Post-Reset Anomaly | Hardware reset-cause register + boot banner | Init order / Uninitialized BSS or `.data` |
