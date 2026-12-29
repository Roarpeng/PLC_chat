FUNCTION_BLOCK AF_UnitModeStateManager
VAR_INPUT
    i_iModeRequest : INT;  // 请求的模式：1 生产，2 维护，3 手动，0 不切换
    i_wEnabledModes : WORD := 16#000E;  // 允许切换的模式位掩码（bit1 生产，bit2 维护，bit3 手动）
    i_bCmdReset : BOOL;  // 命令：复位
    i_bCmdStart : BOOL;  // 命令：启动
    i_bCmdStop : BOOL;  // 命令：停止
    i_bCmdHold : BOOL;  // 命令：保持
    i_bCmdUnhold : BOOL;  // 命令：解除保持
    i_bCmdSuspend : BOOL;  // 命令：挂起
    i_bCmdUnsuspend : BOOL;  // 命令：解除挂起
    i_bCmdAbort : BOOL;  // 命令：中止
    i_bCmdClear : BOOL;  // 命令：清除
    i_bScClearing : BOOL;  // Clearing 的动作已完成
    i_bScStopping : BOOL;  // Stopping 的动作已完成
    i_bScAborting : BOOL;  // Aborting 的动作已完成
    i_bScResetting : BOOL;  // Resetting 的动作已完成
    i_bScStarting : BOOL;  // Starting 的动作已完成
    i_bScHolding : BOOL;  // Holding 的动作已完成
    i_bScUnholding : BOOL;  // Unholding 的动作已完成
    i_bScSuspending : BOOL;  // Suspending 的动作已完成
    i_bScUnsuspending : BOOL;  // Unsuspending 的动作已完成
    i_bScExecute : BOOL;  // Execute 的动作已完成
    i_bScCompleting : BOOL;  // Completing 的动作已完成
END_VAR
VAR_OUTPUT
    o_iMode : INT;  // 当前模式：1 生产，2 维护，3 手动
    o_iState : INT;  // 当前状态，PackML 编号
    o_iPrevState : INT;  // 上一个状态，PackML 编号
    o_bChanged : BOOL;  // 本扫描周期状态变过
    o_diTransitionCount : DINT;  // 累计状态切换次数
    o_diStateScans : DINT;  // 当前状态持续扫描周期数
END_VAR
VAR
    stat_iMode : INT := 1;  // 上电是生产模式
    stat_iState : INT := 2;  // 上电是 Stopped
    stat_iPrevState : INT := 2;
    stat_diTransitionCount : DINT := 0;
    stat_diStateScans : DINT := 0;
END_VAR
VAR_TEMP
    tmp_i : INT;
    tmp_iBefore : INT;
    tmp_iAtCall : INT;
    tmp_wMask : WORD;
    tmp_bReset : BOOL;
    tmp_bStart : BOOL;
    tmp_bStop : BOOL;
    tmp_bHold : BOOL;
    tmp_bUnhold : BOOL;
    tmp_bSuspend : BOOL;
    tmp_bUnsuspend : BOOL;
    tmp_bAbort : BOOL;
    tmp_bClear : BOOL;
    tmp_bScClearing : BOOL;
    tmp_bScStopping : BOOL;
    tmp_bScAborting : BOOL;
    tmp_bScResetting : BOOL;
    tmp_bScStarting : BOOL;
    tmp_bScHolding : BOOL;
    tmp_bScUnholding : BOOL;
    tmp_bScSuspending : BOOL;
    tmp_bScUnsuspending : BOOL;
    tmp_bScExecute : BOOL;
    tmp_bScCompleting : BOOL;
END_VAR

// 自举实现，不是西门子官方库。状态编号和转移按 OMAC PackML：
// 1 Clearing，2 Stopped，3 Starting，4 Idle，5 Suspended，6 Execute，7 Stopping，8 Aborting，9 Aborted，
// 10 Holding，11 Held，12 Unholding，13 Suspending，14 Unsuspending，15 Resetting，16 Completing，17 Complete
      tmp_bReset := i_bCmdReset;
      tmp_bStart := i_bCmdStart;
      tmp_bStop := i_bCmdStop;
      tmp_bHold := i_bCmdHold;
      tmp_bUnhold := i_bCmdUnhold;
      tmp_bSuspend := i_bCmdSuspend;
      tmp_bUnsuspend := i_bCmdUnsuspend;
      tmp_bAbort := i_bCmdAbort;
      tmp_bClear := i_bCmdClear;
      tmp_bScClearing := i_bScClearing;
      tmp_bScStopping := i_bScStopping;
      tmp_bScAborting := i_bScAborting;
      tmp_bScResetting := i_bScResetting;
      tmp_bScStarting := i_bScStarting;
      tmp_bScHolding := i_bScHolding;
      tmp_bScUnholding := i_bScUnholding;
      tmp_bScSuspending := i_bScSuspending;
      tmp_bScUnsuspending := i_bScUnsuspending;
      tmp_bScExecute := i_bScExecute;
      tmp_bScCompleting := i_bScCompleting;
      tmp_iAtCall := stat_iState;

// 模式只在 Stopped、Idle、Aborted 里切换，且必须在 i_wEnabledModes 允许掩码中
      IF (i_iModeRequest >= 1) AND (i_iModeRequest <= 15) AND (i_iModeRequest <> stat_iMode) THEN
         tmp_wMask := WORD#1;
         FOR tmp_i := 1 TO i_iModeRequest DO
            tmp_wMask := SHL(IN := tmp_wMask, N := 1);
         END_FOR;
         IF ((i_wEnabledModes AND tmp_wMask) <> WORD#0) AND ((stat_iState = 2) OR (stat_iState = 4) OR (stat_iState = 9)) THEN
            stat_iMode := i_iModeRequest;
         END_IF;
      END_IF;

// 一个扫描周期里最多连续走 8 次转移。每条命令和每个完成信号只用一次，所以不会原地打转。
// 这样报警到 Aborted、复位后回到 Execute 都在一个周期内完成，步序不会因为状态机多等几个周期。
      FOR tmp_i := 1 TO 8 DO
         tmp_iBefore := stat_iState;
         IF tmp_bAbort AND (stat_iState <> 8) AND (stat_iState <> 9) THEN
// 中止优先于其它所有命令
            stat_iState := 8;
            tmp_bAbort := FALSE;
         ELSIF tmp_bStop AND (stat_iState <> 7) AND (stat_iState <> 2) AND (stat_iState <> 8) AND (stat_iState <> 9) AND (stat_iState <> 1) THEN
            stat_iState := 7;
            tmp_bStop := FALSE;
         ELSE
            CASE stat_iState OF
               1:
                  IF tmp_bScClearing THEN
                     stat_iState := 2;
                     tmp_bScClearing := FALSE;
                  END_IF;
               2:
                  IF tmp_bReset THEN
                     stat_iState := 15;
                     tmp_bReset := FALSE;
                  END_IF;
               3:
                  IF tmp_bScStarting THEN
                     stat_iState := 6;
                     tmp_bScStarting := FALSE;
                  END_IF;
               4:
                  IF tmp_bStart THEN
                     stat_iState := 3;
                     tmp_bStart := FALSE;
                  END_IF;
               5:
                  IF tmp_bUnsuspend THEN
                     stat_iState := 14;
                     tmp_bUnsuspend := FALSE;
                  END_IF;
               6:
                  IF tmp_bHold THEN
                     stat_iState := 10;
                     tmp_bHold := FALSE;
                  ELSIF tmp_bSuspend THEN
                     stat_iState := 13;
                     tmp_bSuspend := FALSE;
                  ELSIF tmp_bScExecute THEN
                     stat_iState := 16;
                     tmp_bScExecute := FALSE;
                  END_IF;
               7:
                  IF tmp_bScStopping THEN
                     stat_iState := 2;
                     tmp_bScStopping := FALSE;
                  END_IF;
               8:
                  IF tmp_bScAborting THEN
                     stat_iState := 9;
                     tmp_bScAborting := FALSE;
                  END_IF;
               9:
                  IF tmp_bClear THEN
                     stat_iState := 1;
                     tmp_bClear := FALSE;
                  END_IF;
               10:
                  IF tmp_bScHolding THEN
                     stat_iState := 11;
                     tmp_bScHolding := FALSE;
                  END_IF;
               11:
                  IF tmp_bUnhold THEN
                     stat_iState := 12;
                     tmp_bUnhold := FALSE;
                  END_IF;
               12:
                  IF tmp_bScUnholding THEN
                     stat_iState := 6;
                     tmp_bScUnholding := FALSE;
                  END_IF;
               13:
                  IF tmp_bScSuspending THEN
                     stat_iState := 5;
                     tmp_bScSuspending := FALSE;
                  END_IF;
               14:
                  IF tmp_bScUnsuspending THEN
                     stat_iState := 6;
                     tmp_bScUnsuspending := FALSE;
                  END_IF;
               15:
                  IF tmp_bScResetting THEN
                     stat_iState := 4;
                     tmp_bScResetting := FALSE;
                  END_IF;
               16:
                  IF tmp_bScCompleting THEN
                     stat_iState := 17;
                     tmp_bScCompleting := FALSE;
                  END_IF;
               17:
                  IF tmp_bReset THEN
                     stat_iState := 15;
                     tmp_bReset := FALSE;
                  END_IF;
               ELSE
// 状态值不在表里，回到 Stopped
                  stat_iState := 2;
            END_CASE;
         END_IF;
         IF stat_iState = tmp_iBefore THEN
            EXIT;
         END_IF;
      END_FOR;

      IF stat_iState <> tmp_iAtCall THEN
         stat_iPrevState := tmp_iAtCall;
         stat_diTransitionCount := stat_diTransitionCount + 1;
         stat_diStateScans := 1;
      ELSE
         stat_diStateScans := stat_diStateScans + 1;
      END_IF;

      o_iMode := stat_iMode;
      o_iState := stat_iState;
      o_iPrevState := stat_iPrevState;
      o_bChanged := (stat_iState <> tmp_iAtCall);
      o_diTransitionCount := stat_diTransitionCount;
      o_diStateScans := stat_diStateScans;
END_FUNCTION_BLOCK
