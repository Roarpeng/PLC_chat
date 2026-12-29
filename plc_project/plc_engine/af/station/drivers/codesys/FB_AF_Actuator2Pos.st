FUNCTION_BLOCK FB_AF_Actuator2Pos
VAR_INPUT
    i_bCmdA : BOOL;  // 驱动到 A 位
    i_bCmdB : BOOL;  // 驱动到 B 位
    i_bAtA : BOOL;  // A 位反馈
    i_bAtB : BOOL;  // B 位反馈，单反馈模式下忽略
    i_bSingleFeedback : BOOL := FALSE;  // TRUE：只有 A 位反馈，B 位反馈取反得到
    i_tTimeout : TIME := T#5s;  // 动作超时
    i_bReset : BOOL;  // 故障复位
END_VAR
VAR_OUTPUT
    o_qA : BOOL;  // A 位输出
    o_qB : BOOL;  // B 位输出
    o_bAtA : BOOL;  // 在 A 位
    o_bAtB : BOOL;  // 在 B 位
    o_bBusy : BOOL;  // 已发命令，尚未到位
    o_bDone : BOOL;  // 已到达命令位
    o_bError : BOOL;  // 故障锁存
    o_bTimeout : BOOL;  // 故障原因：动作超时
    o_bImpossible : BOOL;  // 故障原因：两个反馈同时接通，或两个命令同时为 1
END_VAR
VAR
    stat_tonMove : TON;
END_VAR
VAR_TEMP
    tmp_bAtB : BOOL;
    tmp_bMoving : BOOL;
    tmp_bConflict : BOOL;
END_VAR

// 反馈
      IF i_bSingleFeedback THEN
         tmp_bAtB := NOT i_bAtA;
      ELSE
         tmp_bAtB := i_bAtB;
      END_IF;
      o_bAtA := i_bAtA;
      o_bAtB := tmp_bAtB;
// 输出：命令是电平，输出保持到下一次命令
      IF i_bCmdA AND NOT i_bCmdB THEN
         o_qA := TRUE;
         o_qB := FALSE;
      ELSIF i_bCmdB AND NOT i_bCmdA THEN
         o_qA := FALSE;
         o_qB := TRUE;
      END_IF;
// 状态
      tmp_bMoving := (i_bCmdA AND NOT i_bAtA) OR (i_bCmdB AND NOT tmp_bAtB);
      o_bDone := (i_bCmdA AND i_bAtA) OR (i_bCmdB AND tmp_bAtB);
// 故障
      tmp_bConflict := (i_bCmdA AND i_bCmdB) OR (i_bAtA AND tmp_bAtB);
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
