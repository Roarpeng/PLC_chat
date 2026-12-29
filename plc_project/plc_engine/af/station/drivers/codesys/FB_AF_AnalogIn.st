FUNCTION_BLOCK FB_AF_AnalogIn
VAR_INPUT
    i_rRaw : REAL;  // 原始工程输入值
    i_rScaleMin : REAL := 0.0;  // 量程下限
    i_rScaleMax : REAL := 100.0;  // 量程上限
    i_rRawMin : REAL := 0.0;  // 原始量程下限
    i_rRawMax : REAL := 27648.0;  // 原始量程上限
    i_rHiHi : REAL := 95.0;  // 高高限报警阈值
    i_rHi : REAL := 85.0;  // 高限预警阈值
    i_rLo : REAL := 15.0;  // 低限预警阈值
    i_rLoLo : REAL := 5.0;  // 低低限报警阈值
    i_bReset : BOOL;  // 故障复位
END_VAR
VAR_OUTPUT
    o_rValue : REAL;  // 标定后工程值
    o_bHiHi : BOOL;  // 高高限报警
    o_bHi : BOOL;  // 高限预警
    o_bLo : BOOL;  // 低限预警
    o_bLoLo : BOOL;  // 低低限报警
    o_bError : BOOL;  // 参数或超限故障
END_VAR
VAR_TEMP
    tmp_rSpan : REAL;
END_VAR

      tmp_rSpan := i_rRawMax - i_rRawMin;
      IF i_bReset THEN
         o_bError := FALSE;
      END_IF;
      IF tmp_rSpan <= 0.0 THEN
         o_rValue := 0.0;
         o_bError := TRUE;
      ELSE
         o_rValue := i_rScaleMin + ((i_rRaw - i_rRawMin) / tmp_rSpan) * (i_rScaleMax - i_rScaleMin);
      END_IF;
      o_bHiHi := o_rValue >= i_rHiHi;
      o_bHi := o_rValue >= i_rHi;
      o_bLo := o_rValue <= i_rLo;
      o_bLoLo := o_rValue <= i_rLoLo;
      IF o_bHiHi OR o_bLoLo THEN
         o_bError := TRUE;
      END_IF;
END_FUNCTION_BLOCK
