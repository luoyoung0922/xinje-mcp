PROGRAM PlcDemo
VAR
    X0 : BOOL;
    M3 : BOOL;
    M0 : BOOL;
    X1 : BOOL;
    T0 : BOOL;
    timer_T0 : TON;
    M2 : BOOL;
    M1 : BOOL;
    T1 : BOOL;
    timer_T1 : TON;
END_VAR
M0 := (((X0 AND M3) OR M0) AND NOT (X1));
M3 := (NOT (X0) AND NOT (X1));
timer_T0(IN := M0, PT := T#5000ms);
T0 := timer_T0.Q;
M1 := ((M0 AND NOT (T0)) AND NOT (M2));
timer_T1(IN := ((M0 AND T0) AND NOT (M1)), PT := T#500ms);
T1 := timer_T1.Q;
M2 := (((M0 AND T0) AND T1) AND NOT (M1));
END_PROGRAM