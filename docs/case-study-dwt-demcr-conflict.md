# Technical Case Study: Cortex-M `DEMCR.TRCENA` & `DWT->CYCCNT` Debugger Conflict

> This is a generic, vendor-neutral technical case study built around the synthetic example in [examples/generic-cm4-demo/src/main.c](../examples/generic-cm4-demo/src/main.c). It explains a subtle class of post-detach hangs on ARM Cortex-M targets and how safe `DEMCR` Read-Modify-Write (RMW) cleanup prevents them.

---

## 1. The Shared-Hardware Mechanism

Many bare-metal and RTOS Cortex-M firmwares implement microsecond busy-wait delays or cycle profiling using the ARM CoreSight **DWT (Data Watchpoint and Trace)** cycle counter:

- `CoreDebug->DEMCR` (`0xE000EDFC`): bit 24 (`TRCENA = 0x01000000`) enables the DWT and ITM blocks.
- `DWT->CTRL` (`0xE0001000`): bit 0 (`CYCCNTENA = 0x00000001`) enables the 32-bit cycle counter.
- `DWT->CYCCNT` (`0xE0001004`): free-running CPU cycle counter.

```c
/* Simplified illustration of a common firmware microsecond delay helper */
void demo_dwt_delay_us_unsafe(uint32_t us, uint32_t cpu_hz)
{
    uint32_t start = DWT_CYCCNT;
    uint32_t ticks = (cpu_hz / 1000000U) * us;
    while ((uint32_t)(DWT_CYCCNT - start) < ticks) {
        /* If DEMCR.TRCENA is cleared to 0 by an external debugger,
         * DWT_CYCCNT stops incrementing and this loop never exits. */
    }
}
```

## 2. How an Unconditional `DEMCR = 0` Debugger Cleanup Breaks Firmware

1. During normal firmware startup, firmware sets `DEMCR.TRCENA = 1` and `DWT_CTRL.CYCCNTENA = 1`.
2. A debugger attaches over SWD, halts the CPU briefly, and prepares to detach and resume execution (`leave-running`).
3. If the debugger's teardown routine blindly writes **`DEMCR = 0x00000000`** to disarm vector-catch bits (such as `VC_CORERESET` at bit 0), it simultaneously clears **`DEMCR.TRCENA` (bit 24)**.
4. Even though `monitor go` and GDB `$D` detach succeed with zero faults (`CFSR = 0`, `HFSR = 0`, `IPSR = 0`), the next time a cooperative task calls `demo_dwt_delay_us_unsafe()`, `DWT->CYCCNT` stays frozen and the main scheduler permanently stalls — often misdiagnosed initially as a UART/USB peripheral freeze!

## 3. The Observation Side Effect (`SEGGER InitTarget()`)

When a developer attaches a second time (`Preserve Attach`) to diagnose the hang:
- Even without issuing Reset, probe initialization (`InitTarget()`) may touch `DEMCR` (setting `TRCENA` / `VC_CORERESET`) **before** GDB reads the first register.
- Consequently:
  1. Reading `DEMCR` after attach does **not** prove what `DEMCR` held prior to attach (`demcrState.preAttachRaw` must be reported honestly as `"unknown"`).
  2. Re-enabling `TRCENA` during attach can create a Heisenberg effect if the target is resumed afterward.

## 4. Two-Sided Engineering Remedy

### Debugger Side (Implemented in Companion `jlink-mcp` Fork)
- **Never write `0x00000000` unconditionally to `DEMCR` (`0xE000EDFC`).**
- Perform strict **Read-Modify-Write (RMW)** clearing **only** session-owned `VC_CORERESET` (bit 0, `0x00000001`).
- Strictly preserve `DEMCR.TRCENA` (bit 24), `MON_*` (`bits 16..19`), `DWT_CTRL.CYCCNTENA`, and `DWT_CYCCNT`.
- Verify via readback (`demcrState.trcenaPreserved == true`) before issuing `monitor go`; abort resume if pre-read or readback fails.

### Firmware Side (Defensive Best Practice)
- In firmware delay helpers (see `demo_dwt_delay_us_safe()` in [examples/generic-cm4-demo/src/main.c](../examples/generic-cm4-demo/src/main.c)), defensively check `DEMCR.TRCENA` and `DWT_CTRL.CYCCNTENA` or enforce a bounded fallback iteration counter so an external debugger glitch can never lock up a cooperative scheduler.
