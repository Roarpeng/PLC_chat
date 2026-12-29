FUNCTION_BLOCK FB_AF_ToolId
VAR_INPUT
    i_bPin1 : BOOL;  // 识别针 1
    i_bPin2 : BOOL;  // 识别针 2
    i_bClamped : BOOL;  // 快换盘已夹紧
    i_tSettle : TIME := T#100ms;  // 读数稳定时间
END_VAR
VAR_OUTPUT
    o_iToolNo : INT;  // 工具号：0 没有，1 是 A，2 是 B，3 是 C
    o_bValid : BOOL;  // 读数有效：已夹紧且稳定
END_VAR
VAR
    stat_tonStable : TON;
    stat_iCode : INT;
    stat_bReset : BOOL;
END_VAR
VAR_TEMP
    tmp_iCode : INT;
END_VAR

      tmp_iCode := 0;
      IF i_bPin1 THEN
         tmp_iCode := tmp_iCode + 1;
      END_IF;
      IF i_bPin2 THEN
         tmp_iCode := tmp_iCode + 2;
      END_IF;
// 读数变化时复位稳定定时器
      IF tmp_iCode <> stat_iCode THEN
         stat_iCode := tmp_iCode;
         stat_bReset := TRUE;
      END_IF;
      stat_tonStable(IN := NOT stat_bReset, PT := i_tSettle);
      stat_bReset := FALSE;
      o_iToolNo := stat_iCode;
      o_bValid := i_bClamped AND stat_tonStable.Q AND (stat_iCode <> 0);
END_FUNCTION_BLOCK
