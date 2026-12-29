FUNCTION_BLOCK FB_AF_RobotJob
VAR_INPUT
    i_Sts : UDT_RobotSts;  // 机器人状态区
    i_bEnable : BOOL := TRUE;  // 允许机器人执行
    i_iProgNo : INT;  // 程序号
    i_iParam1 : INT;  // 参数 1
    i_iParam2 : INT;  // 参数 2
    i_bStart : BOOL;  // 脉冲：启动
    i_bHold : BOOL;  // 脉冲：中断作业
    i_bCancel : BOOL;  // 脉冲：取消
    i_bAckErr : BOOL;  // 脉冲：故障确认
    i_bToolClamped : BOOL;  // 脉冲：确认已夹紧
    i_bToolReleased : BOOL;  // 脉冲：确认已松开
    i_tAcceptTimeout : TIME := T#2s;  // 启动后等待接收的时间
    i_tMaxMoveTime : TIME := T#60s;  // 行进和等待确认的最长时间
    i_tMaxJobTime : TIME := T#8h;  // 一次作业的最长时间
    i_tHeartbeatTimeout : TIME := T#3s;  // 心跳丢失判定时间
END_VAR
VAR_OUTPUT
    o_Cmd : UDT_RobotCmd;  // 机器人命令区
    o_bReady : BOOL;  // 1 就绪
    o_bCanAccept : BOOL;  // 能接受新命令：1、5、7、8
    o_bBusy : BOOL;  // 2 到 4、6：命令已接受
    o_bWaitClamp : BOOL;  // 3 等待夹紧
    o_bWaitRelease : BOOL;  // 4 等待松开
    o_bInPos : BOOL;  // 5 已到位
    o_bRunning : BOOL;  // 6 作业中
    o_bSuspended : BOOL;  // 7 已中断
    o_bDone : BOOL;  // 8 完成
    o_bFault : BOOL;  // 9 机器人报故障
    o_bTimeout : BOOL;  // PLC 侧判定超时，锁存到下一条命令
    o_bHeartbeatLost : BOOL;  // 心跳丢失
    o_bToolRun : BOOL;  // 机器人程序要求工具运行
    o_iSegment : INT;  // 当前段号
    o_iErrorCode : INT;  // 机器人故障码
    o_iState : INT;  // 机器人状态码
END_VAR
VAR
    stat_tonStart : TON;
    stat_tonAccept : TON;
    stat_tonExec : TON;
    stat_tonHeart : TON;
    stat_tonAck : TON;
    stat_bLastAlive : BOOL;
    stat_bHeartReset : BOOL;
    stat_bStartOut : BOOL;
    stat_bAcceptPending : BOOL;
    stat_bHoldOut : BOOL;
    stat_bCancelOut : BOOL;
    stat_bAckOut : BOOL;
    stat_bClampOk : BOOL;
    stat_bReleaseOk : BOOL;
END_VAR
VAR_TEMP
    tmp_bAlive : BOOL;
    tmp_tExecPt : TIME;
    tmp_bExecTimeout : BOOL;
END_VAR

// 1. 状态镜像
      o_iState := BYTE_TO_INT(i_Sts.State);
      o_bReady := (o_iState = 1);
// 能接受新命令的状态：就绪、已到位、已中断、完成（接口文档 5.3）
      o_bCanAccept := (o_iState = 1) OR (o_iState = 5) OR (o_iState = 7) OR (o_iState = 8);
      o_bWaitClamp := (o_iState = 3);
      o_bWaitRelease := (o_iState = 4);
      o_bInPos := (o_iState = 5);
      o_bRunning := (o_iState = 6);
      o_bSuspended := (o_iState = 7);
      o_bDone := (o_iState = 8);
      o_bFault := (o_iState = 9);
      o_bBusy := ((o_iState >= 2) AND (o_iState <= 4)) OR (o_iState = 6);
      o_iSegment := i_Sts.Segment;
      o_iErrorCode := i_Sts.ErrorCode;
      o_bToolRun := ((i_Sts.StsBits AND BYTE#16#01) <> 0);
      tmp_bAlive := ((i_Sts.StsBits AND BYTE#16#02) <> 0);

// 2. 心跳：每秒翻转一次，超过设定时间不变就判为丢失
      stat_tonHeart(IN := NOT stat_bHeartReset, PT := i_tHeartbeatTimeout);
      stat_bHeartReset := (tmp_bAlive <> stat_bLastAlive);
      stat_bLastAlive := tmp_bAlive;
      o_bHeartbeatLost := stat_tonHeart.Q;

// 3. 新命令
      IF i_bStart THEN
         o_Cmd.ProgNo := i_iProgNo;
         o_Cmd.Param1 := i_iParam1;
         o_Cmd.Param2 := i_iParam2;
         stat_bStartOut := TRUE;
         stat_bAcceptPending := TRUE;
         o_bTimeout := FALSE;
      END_IF;

// 4. 启动保持：至少 200 ms，并等到机器人置忙碌
      stat_tonStart(IN := stat_bStartOut, PT := T#200ms);
      stat_tonAccept(IN := stat_bAcceptPending, PT := i_tAcceptTimeout);
      IF stat_bStartOut AND stat_tonStart.Q AND o_bBusy THEN
         stat_bStartOut := FALSE;
      END_IF;
      IF stat_bStartOut AND o_bFault THEN
// 机器人拒绝了命令，撤掉启动
         stat_bStartOut := FALSE;
      END_IF;
      IF o_bBusy OR o_bFault THEN
         stat_bAcceptPending := FALSE;
      END_IF;
      IF stat_bAcceptPending AND stat_tonAccept.Q THEN
         stat_bAcceptPending := FALSE;
         o_bTimeout := TRUE;
      END_IF;

// 5. 执行超时：行进和等待确认用行进时限，作业中用作业时限。刚超时的时候让机器人停下
      IF o_iState = 6 THEN
         tmp_tExecPt := i_tMaxJobTime;
      ELSE
         tmp_tExecPt := i_tMaxMoveTime;
      END_IF;
      stat_tonExec(IN := o_bBusy, PT := tmp_tExecPt);
      tmp_bExecTimeout := stat_tonExec.Q AND NOT o_bTimeout;
      IF tmp_bExecTimeout THEN
         IF o_iState = 6 THEN
            stat_bHoldOut := TRUE;
         ELSE
            stat_bCancelOut := TRUE;
         END_IF;
         o_bTimeout := TRUE;
      END_IF;

// 6. 中断、取消：内部保持，机器人到位后清除
      IF i_bHold AND o_bRunning THEN
         stat_bHoldOut := TRUE;
      END_IF;
      IF stat_bHoldOut AND NOT o_bRunning THEN
         stat_bHoldOut := FALSE;
      END_IF;
      IF i_bCancel THEN
         stat_bCancelOut := TRUE;
      END_IF;
      IF stat_bCancelOut AND o_bReady THEN
         stat_bCancelOut := FALSE;
      END_IF;

// 7. 故障确认：保持 200 ms
      IF i_bAckErr THEN
         stat_bAckOut := TRUE;
      END_IF;
      stat_tonAck(IN := stat_bAckOut, PT := T#200ms);
      IF stat_tonAck.Q THEN
         stat_bAckOut := FALSE;
      END_IF;

// 8. 夹紧、松开确认：保持到机器人离开等待状态
      IF i_bToolClamped THEN
         stat_bClampOk := TRUE;
      END_IF;
      IF i_bToolReleased THEN
         stat_bReleaseOk := TRUE;
      END_IF;
      IF NOT o_bWaitClamp THEN
         stat_bClampOk := FALSE;
      END_IF;
      IF NOT o_bWaitRelease THEN
         stat_bReleaseOk := FALSE;
      END_IF;

// 9. 命令字节
      o_Cmd.CmdBits := BYTE#16#00;
      IF i_bEnable THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#01;
      END_IF;
      IF stat_bStartOut THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#02;
      END_IF;
      IF stat_bHoldOut THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#04;
      END_IF;
      IF stat_bCancelOut THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#08;
      END_IF;
      IF stat_bAckOut THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#10;
      END_IF;
      IF stat_bClampOk THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#20;
      END_IF;
      IF stat_bReleaseOk THEN
         o_Cmd.CmdBits := o_Cmd.CmdBits OR BYTE#16#40;
      END_IF;
      o_Cmd.Reserved := BYTE#16#00;
END_FUNCTION_BLOCK
