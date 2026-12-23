#include <stdint.h>
#include <stdbool.h>
/* Offline scan model. Inputs set by caller. */
bool X0;
bool M3;
bool M0;
bool X1;
bool T0;
uint32_t timer_T0;
bool M2;
bool M1;
bool T1;
uint32_t timer_T1;
void plc_scan(uint32_t scan_ms) {
    (void)scan_ms;
    M0 = (((X0 && M3) || M0) && !(X1));
    M3 = (!(X0) && !(X1));
    if (!(M0)) { timer_T0=0; } else if (!timer_T0) { timer_T0=1; } else if (timer_T0<=5000u) { timer_T0+=scan_ms; }
    T0 = (timer_T0 > 5000u);
    M1 = ((M0 && !(T0)) && !(M2));
    if (!(((M0 && T0) && !(M1)))) { timer_T1=0; } else if (!timer_T1) { timer_T1=1; } else if (timer_T1<=500u) { timer_T1+=scan_ms; }
    T1 = (timer_T1 > 500u);
    M2 = (((M0 && T0) && T1) && !(M1));
}