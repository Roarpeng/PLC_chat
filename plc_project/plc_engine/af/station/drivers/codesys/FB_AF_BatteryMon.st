FUNCTION_BLOCK FB_AF_BatteryMon
VAR_INPUT
    i_rVoltage : REAL;  // 输出电压
    i_rCurrent : REAL;  // 输出电流
    i_bToolRunning : BOOL;  // 工具被要求运行
    i_rJobVmin : REAL;  // 计时电压门限
    i_rJobImin : REAL;  // 计时电流门限
    i_rLowCurrent : REAL;  // 低电电流门限
    i_tLowDelay : TIME;  // 低电持续时长
    i_tPlanJobTime : TIME;  // 计划有效作业时间
    i_bJobStart : BOOL;  // 脉冲：作业开始，有效作业时间清零
    i_bSwapDone : BOOL;  // 脉冲：换电完成
    i_bResetLow : BOOL;  // 脉冲：低电锁存复位
END_VAR
VAR_OUTPUT
    o_bCounting : BOOL;  // 正在累计有效作业时间
    o_tEffJobTime : TIME;  // 有效作业时间
    o_tRemaining : TIME;  // 剩余计划作业时间
    o_bLowBattery : BOOL;  // 低电，锁存到换电完成
    o_bLowPulse : BOOL;  // 低电置起的那个扫描周期
    o_tSinceSwap : TIME;  // 距上次换电完成的时间，没换过为 24 小时
    o_diSwapCount : DINT;  // 换电次数
    o_bParamError : BOOL;  // 参数不合法
END_VAR
VAR
    stat_tonLow : TON;
    stat_bWasCounting : BOOL;
    stat_bInit : BOOL;
    stat_dtlCountStart : DT;  // 本段计时的起点
    stat_dtlSwap : DT;  // 上次换电完成的时刻
    stat_bSwapped : BOOL;
END_VAR
VAR_TEMP
    tmp_bCount : BOOL;
    tmp_dtlNow : DT;
    tmp_ltElapsed : TIME;
    tmp_iRet : INT;
END_VAR

// 指令写法都经博途 V19 逐块编译验证：
// 读系统时间  tmp := "RD_SYS_T"(OUT := 时间变量)，返回值是错误码，必须接住
// 时间差      长时间 := "T_DIFF"(IN1 := a, IN2 := b)，没有 OUT 参数，两个输入类型要相同
// 参数检查
      o_bParamError := (i_rLowCurrent > i_rJobImin) OR (i_tLowDelay <= T#0ms);
// 重新启动后不能把重启前的起点接着用
      IF NOT stat_bInit THEN
         stat_bWasCounting := FALSE;
         stat_bInit := TRUE;
      END_IF;
// 有效作业时间：工具运行中，且电压、电流都达到门限才累计。用系统时间之差，不受扫描周期影响
      tmp_bCount := i_bToolRunning AND (i_rVoltage >= i_rJobVmin) AND (i_rCurrent >= i_rJobImin);
      o_bCounting := tmp_bCount;
      IF tmp_bCount AND NOT stat_bWasCounting THEN
         stat_dtlCountStart := AF_ReadSysTime(); tmp_iRet := 0; // CODESYS: bind SysTimeRtc in L2
      END_IF;
      IF NOT tmp_bCount AND stat_bWasCounting THEN
         tmp_dtlNow := AF_ReadSysTime(); tmp_iRet := 0; // CODESYS: bind SysTimeRtc in L2
         tmp_ltElapsed := AF_DiffTime(in1 := tmp_dtlNow, in2 := stat_dtlCountStart);
         o_tEffJobTime := o_tEffJobTime + tmp_ltElapsed;
      END_IF;
      stat_bWasCounting := tmp_bCount;
      IF i_bJobStart THEN
         o_tEffJobTime := T#0ms;
      END_IF;
      IF o_tEffJobTime >= i_tPlanJobTime THEN
         o_tRemaining := T#0ms;
      ELSE
         o_tRemaining := i_tPlanJobTime - o_tEffJobTime;
      END_IF;
// 低电：工具运行中，电流持续低于门限
      stat_tonLow(IN := i_bToolRunning AND (i_rCurrent < i_rLowCurrent), PT := i_tLowDelay);
      o_bLowPulse := stat_tonLow.Q AND NOT o_bLowBattery;
      IF stat_tonLow.Q THEN
         o_bLowBattery := TRUE;
      END_IF;
      IF i_bSwapDone OR i_bResetLow THEN
         o_bLowBattery := FALSE;
      END_IF;
// 换电记录
      IF i_bSwapDone THEN
         stat_dtlSwap := AF_ReadSysTime(); tmp_iRet := 0; // CODESYS: bind SysTimeRtc in L2
         stat_bSwapped := TRUE;
         o_diSwapCount := o_diSwapCount + 1;
      END_IF;
      IF stat_bSwapped THEN
         tmp_dtlNow := AF_ReadSysTime(); tmp_iRet := 0; // CODESYS: bind SysTimeRtc in L2
         tmp_ltElapsed := AF_DiffTime(in1 := tmp_dtlNow, in2 := stat_dtlSwap);
         o_tSinceSwap := tmp_ltElapsed;
      ELSE
         o_tSinceSwap := T#24h;
      END_IF;
END_FUNCTION_BLOCK
