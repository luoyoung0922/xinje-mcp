// FB_StarDelta | XDH-60A32 | 单实例离线示例
// X0 启动，X1 停止（高电平有效）。只使用内部位，不驱动物理输出。
// M0 运行保持，M1 星形命令，M2 三角形命令。
// M3 启动已释放，M4 时钟上一拍，D0 记录 100 ms 上升沿数。

// 上电和停止优先。启动一直按住时，解除停止不会自行重启。
M0 := (M0 OR (X0 AND M3)) AND NOT X1 AND NOT SM2;
M3 := NOT X0 AND NOT X1;

// 首个上升沿用于对齐时钟，随后星形保持 50 个完整周期。
IF NOT M0 THEN
    D0 := 0;
END_IF;
IF M0 AND SM12 AND NOT M4 AND (D0 < 56) THEN
    D0 := D0 + 1;
END_IF;
M4 := SM12;

// D0 从 51 至 55 时两个命令都关闭，间隔 5 个周期后才进入三角形。
M1 := M0 AND (D0 < 51) AND NOT M2;
M2 := M0 AND (D0 >= 56) AND NOT M1;
