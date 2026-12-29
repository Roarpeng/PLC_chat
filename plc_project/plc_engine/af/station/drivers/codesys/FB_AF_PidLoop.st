FUNCTION_BLOCK FB_AF_PidLoop
VAR_INPUT
    i_bEnable : BOOL;  // 回路使能
    i_bManual : BOOL;  // 手动模式
    i_rSetpoint : REAL;  // 设定值
    i_rProcessValue : REAL;  // 过程反馈值
    i_rManualOut : REAL;  // 手动输出值
    i_rKp : REAL := 1.0;  // 比例增益
    i_rTi : REAL := 10.0;  // 积分时间 (s)
    i_rTd : REAL := 0.0;  // 微分时间 (s)
    i_rOutMin : REAL := 0.0;  // 输出下限
    i_rOutMax : REAL := 100.0;  // 输出上限
    i_rSampleTimeS : REAL := 0.01;  // 采样周期 (s)
END_VAR
VAR_OUTPUT
    o_rOutput : REAL;  // 控制输出
    o_rError : REAL;  // 当前偏差
    o_bSaturated : BOOL;  // 输出限幅饱和标志
    o_bFault : BOOL;  // 参数/配置异常
END_VAR
VAR
    stat_rIntegral : REAL := 0.0;
    stat_rPrevErr : REAL := 0.0;
    stat_bFirst : BOOL := TRUE;
END_VAR
VAR_TEMP
    tmp_rErr : REAL;
    tmp_rDeriv : REAL;
    tmp_rRaw : REAL;
END_VAR

      IF i_rOutMin >= i_rOutMax THEN
         o_bFault := TRUE;
         o_rOutput := 0.0;
         RETURN;
      END_IF;
      o_bFault := FALSE;
      tmp_rErr := i_rSetpoint - i_rProcessValue;
      o_rError := tmp_rErr;

      IF NOT i_bEnable THEN
         stat_rIntegral := 0.0;
         stat_rPrevErr := 0.0;
         stat_bFirst := TRUE;
         o_rOutput := i_rOutMin;
         o_bSaturated := FALSE;
         RETURN;
      END_IF;

      IF i_bManual THEN
         stat_rIntegral := i_rManualOut;
         stat_rPrevErr := tmp_rErr;
         tmp_rRaw := i_rManualOut;
      ELSE
         IF (i_rTi > 0.0) AND (i_rSampleTimeS > 0.0) THEN
            stat_rIntegral := stat_rIntegral + (i_rKp * tmp_rErr * (i_rSampleTimeS / i_rTi));
         END_IF;
         IF stat_rIntegral > i_rOutMax THEN
            stat_rIntegral := i_rOutMax;
         ELSIF stat_rIntegral < i_rOutMin THEN
            stat_rIntegral := i_rOutMin;
         END_IF;
         IF (NOT stat_bFirst) AND (i_rSampleTimeS > 0.0) THEN
            tmp_rDeriv := i_rKp * i_rTd * ((tmp_rErr - stat_rPrevErr) / i_rSampleTimeS);
         ELSE
            tmp_rDeriv := 0.0;
         END_IF;
         stat_bFirst := FALSE;
         stat_rPrevErr := tmp_rErr;
         tmp_rRaw := (i_rKp * tmp_rErr) + stat_rIntegral + tmp_rDeriv;
      END_IF;

      IF tmp_rRaw >= i_rOutMax THEN
         o_rOutput := i_rOutMax;
         o_bSaturated := TRUE;
      ELSIF tmp_rRaw <= i_rOutMin THEN
         o_rOutput := i_rOutMin;
         o_bSaturated := TRUE;
      ELSE
         o_rOutput := tmp_rRaw;
         o_bSaturated := FALSE;
      END_IF;
END_FUNCTION_BLOCK
