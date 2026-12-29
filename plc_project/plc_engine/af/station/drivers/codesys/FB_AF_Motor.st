FUNCTION_BLOCK FB_AF_Motor
VAR_INPUT
    i_bCmdFwd : BOOL;  // 正转命令
    i_bCmdRev : BOOL;  // 反转命令
    i_bCmdStop : BOOL;  // 停止命令
    i_bRunning : BOOL;  // 运行反馈
    i_bOverload : BOOL;  // 热继电器/变频故障（TRUE=故障）
    i_bInterlockOk : BOOL := TRUE;  // 运行许可互锁
    i_tStartTimeout : TIME := T#3s;  // 启动反馈超时
    i_bReset : BOOL;  // 故障复位
END_VAR
VAR_OUTPUT
    o_qFwd : BOOL;  // 正转输出
    o_qRev : BOOL;  // 反转输出
    o_bRunning : BOOL;  // 正在运行
    o_bBusy : BOOL;  // 启动中
    o_bError : BOOL;  // 故障锁存
    o_bOverload : BOOL;  // 过载故障
    o_bTimeout : BOOL;  // 启动超时
END_VAR
VAR
    stat_tonStart : TON;
END_VAR
VAR_TEMP
    tmp_bWantRun : BOOL;
END_VAR

      o_bRunning := i_bRunning;
      IF i_bReset THEN
         o_bError := FALSE;
         o_bOverload := FALSE;
         o_bTimeout := FALSE;
      END_IF;
      IF i_bOverload THEN
         o_bError := TRUE;
         o_bOverload := TRUE;
      END_IF;
      IF i_bCmdStop OR o_bError OR NOT i_bInterlockOk OR (i_bCmdFwd AND i_bCmdRev) THEN
         o_qFwd := FALSE;
         o_qRev := FALSE;
      ELSIF i_bCmdFwd THEN
         o_qFwd := TRUE;
         o_qRev := FALSE;
      ELSIF i_bCmdRev THEN
         o_qFwd := FALSE;
         o_qRev := TRUE;
      END_IF;
      tmp_bWantRun := o_qFwd OR o_qRev;
      stat_tonStart(IN := tmp_bWantRun AND NOT i_bRunning, PT := i_tStartTimeout);
      IF stat_tonStart.Q THEN
         o_bError := TRUE;
         o_bTimeout := TRUE;
         o_qFwd := FALSE;
         o_qRev := FALSE;
      END_IF;
      o_bBusy := tmp_bWantRun AND NOT i_bRunning AND NOT o_bError;
END_FUNCTION_BLOCK
