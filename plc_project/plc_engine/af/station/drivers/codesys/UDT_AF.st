TYPE UDT_RobotCmd :
STRUCT
    CmdBits : BYTE;  // 位0 Enable  位1 Start  位2 Hold  位3 Cancel  位4 AckErr  位5 ToolClamped  位6 ToolReleased
    Reserved : BYTE;  // 填 0
    ProgNo : INT;  // 程序号
    Param1 : INT;  // 参数 1
    Param2 : INT;  // 参数 2
END_STRUCT
END_TYPE

TYPE UDT_RobotSts :
STRUCT
    State : BYTE;  // 状态码：0 未就绪 1 就绪 2 执行中 3 等待夹紧 4 等待松开 5 已到位 6 作业中 7 已中断 8 完成 9 故障
    StsBits : BYTE;  // 位0 ToolRun  位1 Alive
    ActProgNo : INT;  // 程序号回显
    Segment : INT;  // 作业中当前段号
    ErrorCode : INT;  // 机器人故障码
END_STRUCT
END_TYPE

TYPE UDT_AF_Alarm :
STRUCT
    No : DINT;  // 报警流水号
    Station : INT;  // 工位
    Component : INT;  // 执行元件
    Problem : INT;  // 问题
    Extra : INT;  // 附加码
    TaskNo : DINT;  // 关联任务号
    ReqId : DINT;  // 关联请求编号
    Stamp : DT;  // 发生时刻。Time 和 AT 都是保留字，不能当成员名
END_STRUCT
END_TYPE
