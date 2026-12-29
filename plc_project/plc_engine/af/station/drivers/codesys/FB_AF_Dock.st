FUNCTION_BLOCK FB_AF_Dock
VAR_INPUT
    i_bOpen : BOOL;  // 打开：保护气缸伸出
    i_bClose : BOOL;  // 关闭：保护气缸缩回
    i_bProtExtPos : BOOL;  // 保护气缸伸出到位，没有这个传感器时保持 FALSE
    i_bProtHasFeedback : BOOL := FALSE;  // 保护气缸是否带位置反馈
    i_tProtTravelTime : TIME := T#1500ms;  // 没有反馈时，动作确认时间
    i_bToolPosA : BOOL;  // 工具在位传感器 1
    i_bToolPosB : BOOL;  // 工具在位传感器 2
    i_tMismatchTime : TIME := T#2s;  // 两个在位传感器读数相反的确认时间
    i_tTimeout : TIME := T#5s;  // 带反馈时的动作超时
    i_bReset : BOOL;  // 故障复位
END_VAR
VAR_OUTPUT
    o_qProtExt : BOOL;  // 保护气缸伸出
    o_qProtRet : BOOL;  // 保护气缸缩回
    o_bToolPresent : BOOL;  // 两个在位传感器都接通
    o_bOpened : BOOL;  // 已打开
    o_bClosed : BOOL;  // 已关闭
    o_bBusy : BOOL;  // 动作中
    o_bMismatch : BOOL;  // 两个在位传感器读数相反
    o_bError : BOOL;  // 故障锁存
    o_bTimeout : BOOL;  // 故障原因：动作超时
END_VAR
VAR
    stat_Prot : FB_AF_Actuator2Pos;
    stat_tonTravel : TON;
    stat_tonMismatch : TON;
    stat_bLastOpen : BOOL;
    stat_bLastClose : BOOL;
    stat_bTravelReset : BOOL;
END_VAR
VAR_TEMP
    tmp_bCmd : BOOL;
    tmp_bCmdChanged : BOOL;
    tmp_bArrived : BOOL;
    tmp_tProtTimeout : TIME;
END_VAR

// 保护气缸：没有反馈时关闭它的超时监测，改由本块按时间确认
      IF i_bProtHasFeedback THEN
         tmp_tProtTimeout := i_tTimeout;
      ELSE
         tmp_tProtTimeout := T#24h;
      END_IF;
      stat_Prot(
         i_bCmdA := i_bOpen, i_bCmdB := i_bClose,
         i_bAtA := i_bProtExtPos, i_bAtB := FALSE,
         i_bSingleFeedback := FALSE, i_tTimeout := tmp_tProtTimeout,
         i_bReset := i_bReset,
         o_qA => o_qProtExt, o_qB => o_qProtRet);
// 命令变化时复位行程定时器
      tmp_bCmd := i_bOpen XOR i_bClose;
      tmp_bCmdChanged := (i_bOpen <> stat_bLastOpen) OR (i_bClose <> stat_bLastClose);
      stat_bLastOpen := i_bOpen;
      stat_bLastClose := i_bClose;
      stat_tonTravel(IN := tmp_bCmd AND NOT stat_bTravelReset, PT := i_tProtTravelTime);
      stat_bTravelReset := tmp_bCmdChanged;
// 到位确认：有反馈看反馈，没有反馈按时间
      IF i_bOpen AND NOT i_bClose THEN
         IF i_bProtHasFeedback THEN
            tmp_bArrived := i_bProtExtPos;
         ELSE
            tmp_bArrived := stat_tonTravel.Q;
         END_IF;
      ELSIF i_bClose AND NOT i_bOpen THEN
         tmp_bArrived := stat_tonTravel.Q AND (NOT i_bProtHasFeedback OR NOT i_bProtExtPos);
      ELSE
         tmp_bArrived := FALSE;
      END_IF;
      o_bOpened := i_bOpen AND tmp_bArrived;
      o_bClosed := i_bClose AND tmp_bArrived;
      o_bBusy := tmp_bCmd AND NOT tmp_bArrived AND NOT stat_Prot.o_bError;
// 工具在位
      o_bToolPresent := i_bToolPosA AND i_bToolPosB;
      stat_tonMismatch(IN := (i_bToolPosA XOR i_bToolPosB), PT := i_tMismatchTime);
      o_bMismatch := stat_tonMismatch.Q;
      o_bError := stat_Prot.o_bError;
      o_bTimeout := stat_Prot.o_bTimeout;
END_FUNCTION_BLOCK
