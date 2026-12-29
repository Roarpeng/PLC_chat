FUNCTION_BLOCK FB_AF_MotionMultiAxis
VAR_INPUT
    i_bPower : BOOL;  // MC_Power 使能
    i_bHome : BOOL;  // MC_Home 回零
    i_bMoveAbs : BOOL;  // MC_MoveAbsolute 绝对定位
    i_bSyncEnable : BOOL;  // MC_GearIn/CamIn 主从同步使能
    i_bStop : BOOL;  // MC_Stop 停止
    i_bReset : BOOL;  // MC_Reset 故障复位
    i_rTargetPos : REAL := 0.0;  // 目标位置
    i_rVelocity : REAL := 100.0;  // 目标速度
    i_rMasterPos : REAL := 0.0;  // 主轴实际位置 (电子齿轮/凸轮)
    i_rGearRatio : REAL := 1.0;  // 齿轮比
    i_iMode : INT := 0;  // 0 定位, 1 速度, 2 齿轮从轴, 3 凸轮从轴
END_VAR
VAR_OUTPUT
    o_bPowered : BOOL;  // 伺服上电完成
    o_bHomed : BOOL;  // 回零完成
    o_bInPosition : BOOL;  // 定位到位
    o_bInSync : BOOL;  // 主从同步啮合完成
    o_bBusy : BOOL;  // 执行中
    o_bError : BOOL;  // 故障标志
    o_rActPos : REAL;  // 当前实际位置
END_VAR
VAR
    stat_rPos : REAL := 0.0;
    stat_bHomed : BOOL := FALSE;
    stat_bError : BOOL := FALSE;
END_VAR

      IF i_bReset THEN
         stat_bError := FALSE;
      END_IF;
      IF i_bStop OR (NOT i_bPower) OR stat_bError THEN
         o_bPowered := FALSE;
         o_bBusy := FALSE;
         o_bInSync := FALSE;
         o_bInPosition := FALSE;
         o_bHomed := stat_bHomed;
         o_bError := stat_bError;
         o_rActPos := stat_rPos;
         RETURN;
      END_IF;

      o_bPowered := TRUE;
      o_bError := stat_bError;
      IF i_bHome THEN
         stat_rPos := 0.0;
         stat_bHomed := TRUE;
         o_bInPosition := TRUE;
         o_bInSync := FALSE;
         o_bBusy := FALSE;
      ELSIF (i_iMode >= 2) AND i_bSyncEnable THEN
         stat_rPos := i_rMasterPos * i_rGearRatio;
         o_bInSync := TRUE;
         o_bInPosition := TRUE;
         o_bBusy := TRUE;
      ELSIF i_bMoveAbs THEN
         stat_rPos := i_rTargetPos;
         o_bInPosition := TRUE;
         o_bInSync := FALSE;
         o_bBusy := FALSE;
      ELSE
         o_bInSync := FALSE;
         o_bBusy := FALSE;
      END_IF;
      o_bHomed := stat_bHomed;
      o_rActPos := stat_rPos;
END_FUNCTION_BLOCK
