FUNCTION_BLOCK FB_AF_Valve1Sol
VAR_INPUT
    i_bCmdWork : BOOL;  // 驱动到工作位
    i_bCmdHome : BOOL;  // 驱动回原点位（失电复位）
    i_bAtWork : BOOL;  // 工作位反馈
    i_bAtHome : BOOL;  // 原点位反馈
    i_tTimeout : TIME := T#5s;  // 动作超时
    i_bReset : BOOL;  // 故障复位
END_VAR
VAR_OUTPUT
    o_qWork : BOOL;  // 单控电磁阀输出
    o_bAtWork : BOOL;  // 在工作位
    o_bAtHome : BOOL;  // 在原点位
    o_bBusy : BOOL;  // 已发命令，尚未到位
    o_bDone : BOOL;  // 已到达命令位
    o_bError : BOOL;  // 故障锁存
    o_bTimeout : BOOL;  // 故障原因：动作超时
    o_bImpossible : BOOL;  // 故障原因：双命令或双反馈同时接通
END_VAR
VAR
    stat_tonMove : TON;
END_VAR
VAR_TEMP
    tmp_bMoving : BOOL;
    tmp_bConflict : BOOL;
END_VAR

      o_bAtWork := i_bAtWork;
      o_bAtHome := i_bAtHome;
      IF i_bCmdWork AND NOT i_bCmdHome THEN
         o_qWork := TRUE;
      ELSIF i_bCmdHome AND NOT i_bCmdWork THEN
         o_qWork := FALSE;
      END_IF;
      tmp_bMoving := (i_bCmdWork AND NOT i_bAtWork) OR (i_bCmdHome AND NOT i_bAtHome);
      o_bDone := (i_bCmdWork AND i_bAtWork) OR (i_bCmdHome AND i_bAtHome);
      tmp_bConflict := (i_bCmdWork AND i_bCmdHome) OR (i_bAtWork AND i_bAtHome);
      stat_tonMove(IN := tmp_bMoving, PT := i_tTimeout);
      IF i_bReset THEN
         o_bError := FALSE;
      END_IF;
      IF tmp_bConflict OR stat_tonMove.Q THEN
         o_bError := TRUE;
      END_IF;
      o_bImpossible := o_bError AND tmp_bConflict;
      o_bTimeout := o_bError AND NOT tmp_bConflict;
      o_bBusy := tmp_bMoving AND NOT o_bError;
END_FUNCTION_BLOCK
