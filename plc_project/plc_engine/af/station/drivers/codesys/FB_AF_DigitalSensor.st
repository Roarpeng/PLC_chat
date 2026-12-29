FUNCTION_BLOCK FB_AF_DigitalSensor
VAR_INPUT
    i_bRaw : BOOL;  // 原始数字量输入
    i_bInvert : BOOL := FALSE;  // 是否取反（常闭触点）
    i_tOnDelay : TIME := T#20ms;  // 接通防抖滤波时间
    i_tOffDelay : TIME := T#20ms;  // 断开防抖滤波时间
END_VAR
VAR_OUTPUT
    o_bActive : BOOL;  // 滤波后有效状态
    o_bRising : BOOL;  // 上升沿单周期脉冲
    o_bFalling : BOOL;  // 下降沿单周期脉冲
END_VAR
VAR
    stat_tonOn : TON;
    stat_tofOff : TOF;
    stat_bPrev : BOOL;
END_VAR
VAR_TEMP
    tmp_bSignal : BOOL;
END_VAR

      tmp_bSignal := i_bRaw XOR i_bInvert;
      stat_tonOn(IN := tmp_bSignal, PT := i_tOnDelay);
      stat_tofOff(IN := stat_tonOn.Q, PT := i_tOffDelay);
      o_bActive := stat_tofOff.Q;
      o_bRising := o_bActive AND NOT stat_bPrev;
      o_bFalling := NOT o_bActive AND stat_bPrev;
      stat_bPrev := o_bActive;
END_FUNCTION_BLOCK
