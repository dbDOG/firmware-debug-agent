/*
 * Generic ARM Cortex-M4 Teaching Example for firmware-debug-agent
 *
 * Purely synthetic, vendor-neutral reference code illustrating:
 *   1. Global & local variable observation in GDB
 *   2. Periodic cooperative heartbeat task suitable for hardware breakpoints
 *   3. Cortex-M DEMCR.TRCENA / DWT->CYCCNT resource-sharing hazard & safe guard
 *
 * Status: Synthetic teaching illustration only (not compiled or hardware-tested).
 */

#include <stdint.h>

/* Architectural ARM Cortex-M CoreDebug / DWT register addresses (CMSIS standard) */
#define COREDEBUG_DEMCR_ADDR   (0xE000EDFCUL)
#define DWT_CTRL_ADDR          (0xE0001000UL)
#define DWT_CYCCNT_ADDR        (0xE0001004UL)

#define COREDEBUG_DEMCR_TRCENA (1UL << 24)
#define DWT_CTRL_CYCCNTENA     (1UL << 0)

#define REG32(addr) (*(volatile uint32_t *)(addr))

typedef struct {
    uint32_t last_heartbeat_ms;
    uint32_t led_toggle_count;
    uint32_t dwt_fallback_count;
    uint8_t  fault_latched;
} demo_runtime_state_t;

/* Global symbols observable via GDB (`print g_tick_ms`, `print g_demo_state`) */
volatile uint32_t g_tick_ms = 0U;
volatile uint32_t g_heartbeat_count = 0U;
demo_runtime_state_t g_demo_state = {0U, 0U, 0U, 0U};

void demo_dwt_init(void)
{
    REG32(COREDEBUG_DEMCR_ADDR) |= COREDEBUG_DEMCR_TRCENA;
    REG32(DWT_CYCCNT_ADDR) = 0U;
    REG32(DWT_CTRL_ADDR) |= DWT_CTRL_CYCCNTENA;
}

/*
 * Teaching example A (UNSAFE under debuggers that zero DEMCR on detach):
 * If an unpatched debugger clears DEMCR.TRCENA = 0, DWT_CYCCNT freezes
 * and this loop blocks the cooperative main loop indefinitely.
 */
void demo_dwt_delay_us_unsafe(uint32_t delay_us, uint32_t cpu_hz)
{
    uint32_t start_cycles = REG32(DWT_CYCCNT_ADDR);
    uint32_t wait_cycles = (cpu_hz / 1000000UL) * delay_us;
    while ((uint32_t)(REG32(DWT_CYCCNT_ADDR) - start_cycles) < wait_cycles) {
        /* Unbounded wait on DWT->CYCCNT */
    }
}

/*
 * Teaching example B (DEFENSIVE):
 * Verifies TRCENA & CYCCNTENA and caps iterations so external debug-register
 * disruption cannot permanently freeze cooperative scheduling.
 */
void demo_dwt_delay_us_safe(uint32_t delay_us, uint32_t cpu_hz)
{
    uint32_t demcr = REG32(COREDEBUG_DEMCR_ADDR);
    uint32_t ctrl = REG32(DWT_CTRL_ADDR);
    if (((demcr & COREDEBUG_DEMCR_TRCENA) == 0U) ||
        ((ctrl & DWT_CTRL_CYCCNTENA) == 0U)) {
        g_demo_state.dwt_fallback_count++;
        REG32(COREDEBUG_DEMCR_ADDR) = demcr | COREDEBUG_DEMCR_TRCENA;
        REG32(DWT_CTRL_ADDR) = ctrl | DWT_CTRL_CYCCNTENA;
    }

    uint32_t start_cycles = REG32(DWT_CYCCNT_ADDR);
    uint32_t wait_cycles = (cpu_hz / 1000000UL) * delay_us;
    uint32_t guard = wait_cycles + 1024U;
    while (((uint32_t)(REG32(DWT_CYCCNT_ADDR) - start_cycles) < wait_cycles) &&
           (guard > 0U)) {
        guard--;
    }
}

/*
 * Periodic heartbeat task designed for GDB H2/H3 inspection:
 * Setting a hardware breakpoint after `elapsed_ms` is computed lets GDB
 * inspect initialized locals (`period_ms`, `now_ms`, `elapsed_ms`, `is_due`)
 * and step cleanly across consecutive non-call statements.
 */
void demo_heartbeat_task(uint32_t period_ms)
{
    uint32_t now_ms = g_tick_ms;
    uint32_t elapsed_ms = (uint32_t)(now_ms - g_demo_state.last_heartbeat_ms);
    uint8_t is_due = (elapsed_ms >= period_ms) ? 1U : 0U;

    if (g_demo_state.fault_latched != 0U) {
        return;
    }

    if (is_due != 0U) {
        g_demo_state.last_heartbeat_ms = now_ms;
        g_demo_state.led_toggle_count++;
        g_heartbeat_count++;
    }
}

int main(void)
{
    const uint32_t demo_cpu_hz = 64000000UL;
    demo_dwt_init();

    for (;;) {
        demo_heartbeat_task(500U);
        demo_dwt_delay_us_safe(100U, demo_cpu_hz);
        g_tick_ms++;
    }
}
