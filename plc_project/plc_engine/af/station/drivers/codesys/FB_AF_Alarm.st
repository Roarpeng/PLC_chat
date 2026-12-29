FUNCTION_BLOCK FB_AF_Alarm
VAR_INPUT
    i_bRaise : BOOL;  // 脉冲：产生一条报警
    i_iStation : INT;  // 工位
    i_iComponent : INT;  // 执行元件
    i_iProblem : INT;  // 问题
    i_iExtra : INT;  // 附加码
    i_diTaskNo : DINT;  // 关联任务号
    i_diReqId : DINT;  // 关联请求编号
    i_bReset : BOOL;  // 脉冲：上位机复位
END_VAR
VAR_OUTPUT
    o_bActive : BOOL;  // 有首出故障
    o_First : UDT_AF_Alarm;  // 首出故障
    o_diCount : DINT;  // 报警流水号
    o_iHistoryIndex : INT;  // 历史区当前下标
END_VAR
VAR
    stat_History : ARRAY[1..16] OF UDT_AF_Alarm;  // 最近 16 条报警
    stat_iIndex : INT;
END_VAR
VAR_TEMP
    tmp_dtlNow : DT;
    tmp_iRet : INT;
END_VAR

      IF i_bReset THEN
         o_bActive := FALSE;
      END_IF;
      IF i_bRaise THEN
         o_diCount := o_diCount + 1;
// 读系统时间：OUT 是时刻，返回值是错误码，两边都要接
         tmp_dtlNow := AF_ReadSysTime(); tmp_iRet := 0; // CODESYS: bind SysTimeRtc in L2
         stat_iIndex := stat_iIndex + 1;
         IF stat_iIndex > 16 THEN
            stat_iIndex := 1;
         END_IF;
         stat_History[stat_iIndex].No := o_diCount;
         stat_History[stat_iIndex].Station := i_iStation;
         stat_History[stat_iIndex].Component := i_iComponent;
         stat_History[stat_iIndex].Problem := i_iProblem;
         stat_History[stat_iIndex].Extra := i_iExtra;
         stat_History[stat_iIndex].TaskNo := i_diTaskNo;
         stat_History[stat_iIndex].ReqId := i_diReqId;
         stat_History[stat_iIndex].Stamp := tmp_dtlNow;
         IF NOT o_bActive THEN
// 第一条触发的报警锁存为首出故障，后面的只进历史
            o_First := stat_History[stat_iIndex];
            o_bActive := TRUE;
         END_IF;
      END_IF;
      o_iHistoryIndex := stat_iIndex;
END_FUNCTION_BLOCK
