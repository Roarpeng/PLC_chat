FUNCTION_BLOCK FB_AF_ServoAxis
VAR_INPUT
    i_bEnable : BOOL;  // 轴使能命令
    i_bHome : BOOL;  // 回零命令
    i_bMoveAbs : BOOL;  // 绝对定位触发
    i_bMoveRel : BOOL;  // 相对定位触发
    i_bJogPos : BOOL;  // 正向点动
    i_bJogNeg : BOOL;  // 反向点动
    i_bStop : BOOL;  // 停止命令
    i_rTargetPos : REAL;  // 目标位置
    i_rVelocity : REAL := 100.0;  // 目标速度
    i_bHwReady : BOOL;  // 驱动器就绪反馈
    i_bHwHomed : BOOL;  // 已回零反馈
    i_bHwInPos : BOOL;  // 定位到位反馈
    i_bHwFault : BOOL;  // 驱动器故障反馈
    i_rHwActPos : REAL;  // 实际位置反馈
    i_tTimeout : TIME := T#15s;  // 运动超时
    i_bReset : BOOL;  // 故障复位
END_VAR
VAR_OUTPUT
    o_qEnable : BOOL;  // 输出到轴使能
    o_qHome : BOOL;  // 输出到回零
    o_qMoveAbs : BOOL;  // 输出到绝对定位
    o_qMoveRel : BOOL;  // 输出到相对定位
    o_qJogPos : BOOL;  // 输出到正向点动
    o_qJogNeg : BOOL;  // 输出到反向点动
    o_qStop : BOOL;  // 输出到停止
    o_rCmdPos : REAL;  // 命令位置
    o_rCmdVel : REAL;  // 命令速度
    o_bReady : BOOL;  // 轴就绪
    o_bHomed : BOOL;  // 轴已回零
    o_bInPos : BOOL;  // 定位完成
    o_bBusy : BOOL;  // 运动中
    o_bError : BOOL;  // 故障锁存
    o_bTimeout : BOOL;  // 运动超时
    o_rActPos : REAL;  // 实际位置
END_VAR
VAR
    stat_tonMove : TON;
END_VAR
VAR_TEMP
    tmp_bMoving : BOOL;
END_VAR

      o_bReady := i_bHwReady;
      o_bHomed := i_bHwHomed;
      o_bInPos := i_bHwInPos;
      o_rActPos := i_rHwActPos;
      IF i_bReset THEN
         o_bError := FALSE;
         o_bTimeout := FALSE;
      END_IF;
      IF i_bHwFault THEN
         o_bError := TRUE;
      END_IF;
      o_qEnable := i_bEnable AND NOT o_bError;
      o_qStop := i_bStop OR o_bError;
      o_qHome := i_bHome AND o_qEnable AND NOT i_bStop;
      o_qMoveAbs := i_bMoveAbs AND o_qEnable AND NOT i_bStop;
      o_qMoveRel := i_bMoveRel AND o_qEnable AND NOT i_bStop;
      o_qJogPos := i_bJogPos AND o_qEnable AND NOT i_bStop AND NOT i_bJogNeg;
      o_qJogNeg := i_bJogNeg AND o_qEnable AND NOT i_bStop AND NOT i_bJogPos;
      o_rCmdPos := i_rTargetPos;
      o_rCmdVel := i_rVelocity;
      tmp_bMoving := (o_qHome AND NOT i_bHwHomed) OR ((o_qMoveAbs OR o_qMoveRel) AND NOT i_bHwInPos);
      stat_tonMove(IN := tmp_bMoving, PT := i_tTimeout);
      IF stat_tonMove.Q THEN
         o_bError := TRUE;
         o_bTimeout := TRUE;
      END_IF;
      o_bBusy := tmp_bMoving AND NOT o_bError;
END_FUNCTION_BLOCK
