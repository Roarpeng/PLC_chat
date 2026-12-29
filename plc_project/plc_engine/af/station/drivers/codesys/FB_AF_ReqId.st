FUNCTION_BLOCK FB_AF_ReqId
VAR_INPUT
    i_bNew : BOOL;  // 脉冲：产生新编号
    i_iType : INT;  // 类型码，1 换电，2 换附件
    i_iTool : INT;  // 工具号
END_VAR
VAR_OUTPUT
    o_diReqId : DINT;  // 最近一次产生的请求编号
    o_bValid : BOOL;  // 编号有效
END_VAR
VAR
    stat_Seq : ARRAY[1..9] OF UDINT;  // 各类型的流水号，1 到 999999
END_VAR

      IF i_bNew THEN
         IF (i_iType >= 1) AND (i_iType <= 9) AND (i_iTool >= 1) AND (i_iTool <= 9) THEN
            stat_Seq[i_iType] := stat_Seq[i_iType] + 1;
            IF stat_Seq[i_iType] > 999999 THEN
               stat_Seq[i_iType] := 1;
            END_IF;
// 类型码 × 100000000 + 工具号 × 1000000 + 流水号
            o_diReqId := INT_TO_DINT(i_iType) * 100000000 + INT_TO_DINT(i_iTool) * 1000000 + UDINT_TO_DINT(stat_Seq[i_iType]);
            o_bValid := TRUE;
         ELSE
            o_bValid := FALSE;
         END_IF;
      END_IF;
END_FUNCTION_BLOCK
