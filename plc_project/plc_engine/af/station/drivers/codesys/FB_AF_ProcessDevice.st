FUNCTION_BLOCK FB_AF_ProcessDevice
VAR_INPUT
    i_bStart : BOOL;  // 脉冲：启动一次工艺作业（视觉/拧紧/打标）
    i_iJobNo : INT;  // 工艺配方/程序号
    i_bAbort : BOOL;  // 脉冲：中止当前作业
    i_bReset : BOOL;  // 脉冲：故障复位
    i_bDevReady : BOOL;  // 设备就绪信号
    i_bDevBusy : BOOL;  // 设备执行中信号
    i_bDevDone : BOOL;  // 设备完成信号
    i_bDevOk : BOOL;  // 工艺结果合格
    i_bDevNg : BOOL;  // 工艺结果不合格
    i_iDevErrCode : INT;  // 设备故障码
    i_tTimeout : TIME := T#10s;  // 作业超时
END_VAR
VAR_OUTPUT
    o_qStart : BOOL;  // 输出到设备启动
    o_iCmdJobNo : INT;  // 输出到设备程序号
    o_qAbort : BOOL;  // 输出到设备中止
    o_bReady : BOOL;  // 就绪
    o_bBusy : BOOL;  // 执行中
    o_bDone : BOOL;  // 完成（保持到下次启动或复位）
    o_bOk : BOOL;  // 合格
    o_bNg : BOOL;  // 不合格
    o_bError : BOOL;  // 故障锁存
    o_bTimeout : BOOL;  // 作业超时
    o_iErrorCode : INT;  // 故障码
END_VAR
VAR
    stat_tonJob : TON;
    stat_bActive : BOOL;
END_VAR

      o_bReady := i_bDevReady;
      o_iErrorCode := i_iDevErrCode;
      IF i_bReset THEN
         o_bError := FALSE;
         o_bTimeout := FALSE;
         o_bDone := FALSE;
         o_bOk := FALSE;
         o_bNg := FALSE;
         stat_bActive := FALSE;
      END_IF;
      IF i_bAbort THEN
         o_qAbort := TRUE;
         o_qStart := FALSE;
         stat_bActive := FALSE;
      ELSE
         o_qAbort := FALSE;
      END_IF;
      IF i_bStart AND i_bDevReady AND NOT o_bError AND NOT i_bAbort THEN
         o_iCmdJobNo := i_iJobNo;
         o_qStart := TRUE;
         stat_bActive := TRUE;
         o_bDone := FALSE;
         o_bOk := FALSE;
         o_bNg := FALSE;
      ELSIF NOT i_bStart THEN
         o_qStart := FALSE;
      END_IF;
      IF stat_bActive AND i_bDevDone THEN
         stat_bActive := FALSE;
         o_bDone := TRUE;
         o_bOk := i_bDevOk AND NOT i_bDevNg;
         o_bNg := i_bDevNg;
      END_IF;
      IF (i_iDevErrCode <> 0) THEN
         o_bError := TRUE;
      END_IF;
      stat_tonJob(IN := stat_bActive, PT := i_tTimeout);
      IF stat_tonJob.Q THEN
         o_bError := TRUE;
         o_bTimeout := TRUE;
         stat_bActive := FALSE;
      END_IF;
      o_bBusy := (stat_bActive OR i_bDevBusy) AND NOT o_bError;
END_FUNCTION_BLOCK
