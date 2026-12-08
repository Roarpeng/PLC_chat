using System.Net;
using System.Text.Json;
using TiaOpenness.Server;

namespace TiaOpenness.Tests;

/// <summary>
/// 调试闭环的纯函数部分：网卡挑选、仿真地址建议、下载请求解析。
/// 这些规则来自 2026-12-05 的 PLCSIM Advanced / Openness 探针，不依赖 Portal 或仿真器。
/// </summary>
public class PlcSimRuntimeTests
{
    private static PlcSimNetInterface Nic(string name, string description, string ipv4 = "192.168.100.128", int prefix = 24, uint index = 1) => new()
    {
        Name = name,
        Description = description,
        IPv4 = ipv4,
        PrefixLength = prefix,
        Index = index,
    };

    [Fact]
    public void AdapterScore_PrefersIsolatedNetworks_AndRejectsPlcSimAdapterItself()
    {
        Assert.Equal(-1, PlcSimRuntime.AdapterScore(Nic("以太网 2", "Siemens PLCSIM Virtual Ethernet Adapter", "169.254.0.43", 16, 7)));
        Assert.Equal(5, PlcSimRuntime.AdapterScore(Nic("vEthernet (Default Switch)", "Hyper-V Virtual Ethernet Adapter", "172.26.48.1", 20, 28)));
        Assert.Equal(4, PlcSimRuntime.AdapterScore(Nic("VMware Network Adapter VMnet1", "VMware Virtual Ethernet Adapter for VMnet1")));
        Assert.Equal(2, PlcSimRuntime.AdapterScore(Nic("vEthernet (WSL)", "Hyper-V Virtual Ethernet Adapter")));
        Assert.Equal(0, PlcSimRuntime.AdapterScore(Nic("Wintun Userspace Tunnel", "Wintun Userspace Tunnel")));
        Assert.Equal(1, PlcSimRuntime.AdapterScore(Nic("Ethernet", "Intel(R) Ethernet Connection I219-V")));
    }

    [Fact]
    public void PickDefaultAdapter_SkipsAdaptersWithoutIPv4_AndNeverReturnsThePlcSimAdapter()
    {
        var picked = PlcSimRuntime.PickDefaultAdapter(new[]
        {
            Nic("以太网 2", "Siemens PLCSIM Virtual Ethernet Adapter", "169.254.0.43", 16, 7),
            Nic("Ethernet0 2", "vmxnet3 Ethernet Adapter", "10.0.0.5", 24, 9),
            Nic("vEthernet (Default Switch)", "Hyper-V Virtual Ethernet Adapter", "172.26.48.1", 20, 28),
            Nic("Ethernet1 2", "vmxnet3 Ethernet Adapter #2", "", 24, 4),
        });
        Assert.Equal("vEthernet (Default Switch)", picked?.Name);

        var noAddress = PlcSimRuntime.PickDefaultAdapter(new[] { Nic("Ethernet1 2", "vmxnet3 Ethernet Adapter #2", "") });
        Assert.Null(noAddress);
    }

    [Fact]
    public void PickDefaultAdapter_FallsBackToPhysicalAdapter_WhenOnlyThatHasAnAddress()
    {
        var picked = PlcSimRuntime.PickDefaultAdapter(new[]
        {
            Nic("以太网 2", "Siemens PLCSIM Virtual Ethernet Adapter", "169.254.0.43", 16, 7),
            Nic("Ethernet", "Intel(R) Ethernet Connection I219-V", "192.168.0.10"),
        });
        Assert.Equal("Ethernet", picked?.Name);
    }

    [Theory]
    [InlineData("192.168.100.128", 24, "192.168.100.200")]
    [InlineData("172.26.48.1", 20, "172.26.48.200")]
    [InlineData("10.1.2.3", 8, "10.1.2.200")]
    [InlineData("192.168.1.1", 25, "")]
    [InlineData("not-an-ip", 24, "")]
    public void SuggestInstanceAddress_KeepsTheAdapterSubnet_AndRefusesLongPrefixes(string adapterIp, int prefix, string expected)
    {
        Assert.Equal(expected, PlcSimRuntime.SuggestInstanceAddress(adapterIp, prefix));
    }

    [Theory]
    [InlineData("255.255.255.0", 24)]
    [InlineData("255.255.240.0", 20)]
    [InlineData("255.0.0.0", 8)]
    public void PrefixLengthOf_CountsMaskBits(string mask, int expected)
    {
        Assert.Equal(expected, PlcSimRuntime.PrefixLengthOf(IPAddress.Parse(mask)));
    }

    [Theory]
    [InlineData("VirtualSwitchMisconfigured")]
    [InlineData("-50, VirtualSwitchMisconfigured")]
    [InlineData("Error Code: -50, VirtualSwitchMisconfigured")]
    public void VirtualSwitchMisconfigured_IsRecognisedInEveryTextForm(string code)
    {
        Assert.True(PlcSimRuntime.IsVirtualSwitchMisconfigured(code));
    }

    [Theory]
    [InlineData("OK")]
    [InlineData("Error Code: -59, AccessDenied")]
    [InlineData("Error Code: -48, CommunicationInterfaceNotAvailable")]
    public void OtherPowerOnResults_AreNotMistakenForTheVirtualSwitch(string code)
    {
        Assert.False(PlcSimRuntime.IsVirtualSwitchMisconfigured(code));
    }

    [Theory]
    [InlineData("Error Code: -50, VirtualSwitchMisconfigured", true)]
    [InlineData("Error Code: -59, AccessDenied", false)]
    public void PowerOnHint_NamesTheDocumentedCauseAndTheWorkaround(string code, bool virtualSwitch)
    {
        var hint = PlcSimRuntime.PowerOnHint(code);
        if (virtualSwitch)
        {
            Assert.Contains("12.3.17", hint);
            // <Local> 绑定不需要管理员：提示给的是完整命令，由人决定要不要提权。
            Assert.Contains("plcsim-repair", hint);
        }
        else Assert.Contains("管理员", hint);
    }

    [Fact]
    public void DefaultNetworkMode_IsTheLocalSingleAdapter_TheOneTiaCanSee()
    {
        // TIA 只在 PLCSIM 虚拟网卡上搜得到实例（2026-12-05 实测）；<Local> 绑定的索引按 API 约定是 0。
        Assert.Equal("TCPIPSingleAdapter", PlcSimRuntime.DefaultNetworkMode);
        Assert.Equal(0u, PlcSimRuntime.LocalBindingIndex);
    }

    [Fact]
    public void RepairCommand_GivesAFullPathLine_WithTheDoubleDashAdapterFlag()
    {
        // 管理员命令提示符默认在 System32：只写文件名或相对路径会找不到；网卡参数命令行只认 --adapter。
        var bare = PlcSimRuntime.RepairCommand(null);
        var closingQuote = bare.IndexOf("\" ", System.StringComparison.Ordinal);
        Assert.True(closingQuote > 1);
        var exe = bare.Substring(1, closingQuote - 1);
        Assert.Equal(".exe", System.IO.Path.GetExtension(exe));
        Assert.True(System.IO.Path.IsPathRooted(exe));
        Assert.EndsWith("\" plcsim-repair", bare);

        var pinned = PlcSimRuntime.RepairCommand("vEthernet (Default Switch)");
        Assert.StartsWith(bare, pinned);
        Assert.EndsWith(" --adapter \"vEthernet (Default Switch)\"", pinned);
    }

    [Fact]
    public void StartRequest_DefaultsToMultiAdapterMode_WithEmptyAdapter()
    {
        var request = PlcSimStartRequest.FromJson(JsonDocument.Parse("""{"name":"af_demo","article":"6ES7 511-1AK01-0AB0"}""").RootElement);
        Assert.Equal("af_demo", request.Name);
        Assert.Equal("6ES7 511-1AK01-0AB0", request.Article);
        Assert.Null(request.NetworkMode);
        Assert.Null(request.Adapter);
        Assert.Equal(90, request.BootTimeoutSeconds);
    }

    [Fact]
    public void DownloadRequest_NeedsExplicitConfirm_AndInfersSoftwareTarget()
    {
        var refused = DownloadRequest.FromJson(JsonDocument.Parse("""{"target":"plcsim"}""").RootElement);
        Assert.False(refused.Confirm);
        Assert.Equal("PlcSimulationAdvanced", refused.TargetForSoftware);

        var device = DownloadRequest.FromJson(JsonDocument.Parse("""{"target":"device","confirm":true,"pcInterface":"vmxnet3"}""").RootElement);
        Assert.True(device.Confirm);
        Assert.Equal("Cpu", device.TargetForSoftware);
        Assert.Equal("vmxnet3", device.PcInterface);

        var explicitTarget = DownloadRequest.FromJson(JsonDocument.Parse("""{"target":"plcsim","confirm":true,"targetForSoftware":"Cpu"}""").RootElement);
        Assert.Equal("Cpu", explicitTarget.TargetForSoftware);
    }

    private static string Hex(byte[] bytes) => string.Join(" ", bytes.Select(b => b.ToString("x2")));

    /// <summary>
    /// 连接诊断发出的三条请求，必须是 2026-12-06 实测里模拟 CPU 应答过（COTP CC、S7 Ack）或复位连接（读 SZL）
    /// 的那三条，逐字节一致；否则诊断结论对不上 TIA 的行为。
    /// </summary>
    [Fact]
    public void ConnectionDiagnosis_FramesTheSameRequestsThatReachedTheSimulatedCpu()
    {
        Assert.Equal("03 00 00 16 11 e0 00 00 00 01 00 c0 01 0a c1 02 01 00 c2 02 01 01",
            Hex(PlcSimRuntime.ConnectionRequest(0x0100, 0x0101)));
        Assert.Equal("03 00 00 18 13 02 f0 80 32 01 00 00 00 01 00 06 00 00 f0 00 00 01 03 c0",
            Hex(PlcSimRuntime.S7Job(PlcSimRuntime.SetupCommunication(), 1)));
        Assert.Equal("03 00 00 1a 15 02 f0 80 32 01 00 00 00 02 00 08 00 00 00 01 12 08 00 11 00 01",
            Hex(PlcSimRuntime.S7Job(PlcSimRuntime.ReadSzl(0x0011, 1), 2)));
    }

    [Fact]
    public void ConnectionDiagnosisText_TellsASimulatorSideRefusalFromAnAddressProblem()
    {
        PlcSimConnectionDiagnosis Diagnosis(string stage) =>
            new() { Stage = stage, InstanceIp = "169.254.0.200", AdapterIp = "169.254.0.43" };

        var reset = PlcSimRuntime.ConnectionDiagnosisText(Diagnosis("identification_reset"));
        Assert.Contains("169.254.0.200", reset);
        Assert.Contains("手册 4.1.2", reset);

        // 断在哪一步会随实例状态前后移动（同一天实测到 S7 协商和读 SZL 两处），结论相同。
        var earlyReset = PlcSimRuntime.ConnectionDiagnosisText(Diagnosis("s7_reset"));
        Assert.Contains("S7 通信协商时复位了连接", earlyReset);
        Assert.Contains("手册 4.1.2", earlyReset);

        var unreachable = PlcSimRuntime.ConnectionDiagnosisText(Diagnosis("unreachable"));
        Assert.Contains("手册 5.2.1", unreachable);

        var answering = PlcSimRuntime.ConnectionDiagnosisText(Diagnosis("answering"));
        Assert.Contains("连接失败的原因不在实例", answering);
    }

    /// <summary>单适配器 &lt;Local&gt; 下实例经 PLCSIM 虚拟网卡与本机通信，地址要落在它（本机 APIPA /16）的子网里。</summary>
    [Fact]
    public void SingleAdapterMode_SuggestsTheInstanceAddressInsideThePlcSimAdapterSubnet()
    {
        var plcSimAdapter = Nic("以太网 2", "Siemens PLCSIM Virtual Ethernet Adapter", "169.254.0.43", 16, 7);
        Assert.True(PlcSimRuntime.IsVirtualAdapter(plcSimAdapter));
        Assert.Equal("169.254.0.200", PlcSimRuntime.SuggestInstanceAddress("169.254.0.43", 16));
        Assert.False(PlcSimRuntime.IsVirtualAdapter(Nic("vEthernet (Default Switch)", "Hyper-V Virtual Ethernet Adapter")));
    }
}
