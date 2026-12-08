using System.Diagnostics;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Reflection;
using System.Text.Json;
using System.Text.Json.Serialization;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>
/// S7-PLCSIM Advanced 实例管理（纯反射，无编译期依赖；未安装时所有入口返回 ok=false + 原因）。
/// 2026-12-05 探针结论：
///  1. 经 API 注册的实例随注册它的进程退出而消失 —— 实例必须由常驻的 serve 进程持有；
///  2. Softbus 模式不提供 OPC UA / Web 服务器（S7-PLCSIM Advanced 手册 9.3 通信能力表），
///     运行监控必须用 TCP/IP 模式；
///  3. 默认走 TCP/IP 单适配器的 &lt;Local&gt; 绑定：本机实测 TIA 只在“Siemens PLCSIM Virtual Ethernet Adapter”
///     这个 PC 接口上搜得到实例，下载也正好选它；多适配器把实例挂到某块网卡上，而 Hyper-V“默认开关”
///     不在 TIA 的 PC 接口列表里，实例对 TIA 不可见。开机后单适配器上电会报 -50 VirtualSwitchMisconfigured
///     （Hyper-V“默认开关”每次开机重建，手册 12.3.17），把绑定重置为 &lt;Local&gt; 后恢复，这一步不需要管理员。
///     绑定调用只在 TCP/IP 模式下存在，Softbus 下返回 -19 NotSupported；
///  4. 没下载过工程的实例是未组态（0.0.0.0）。TIA 界面里首次下载按 MAC 选它，Openness 的 Download 只接受 IP，
///     所以启动时先用 SetIPSuite 把它放进 PLCSIM 虚拟网卡的子网（手册 5.2.1：虚拟网卡必须和实例地址
///     在同一子网，否则实例收到连接请求后回不了包）。SIPSuite4 必须用字符串构造；
///  5. 2026-12-06 实测：实例能被 TIA 搜到、TCP 和 S7 协商都正常，却在读模块识别信息（SZL）时复位连接，
///     TIA 报 Connect to module failed。这是仿真器一侧的问题，由 DiagnoseConnection 在下载失败时区分出来。
/// 只暴露读取：运行监控保持只读，不提供任何 Write* 入口。
/// </summary>
public sealed class PlcSimRuntime : IDisposable
{
    private const string ApiDllEnv = "PLC_PLCSIM_API_DLL";
    private const string ApiDllName = "Siemens.Simatic.Simulation.Runtime.Api.x64.dll";
    private const string Ns = "Siemens.Simatic.Simulation.Runtime.";

    private readonly Assembly _api;
    private readonly object _manager;
    private object? _instance;
    private bool _disposed;
    private bool _tookOverStaleInstance;

    private PlcSimRuntime(Assembly api, object manager)
    {
        _api = api;
        _manager = manager;
    }

    /// <summary>默认地址：映射网卡所在子网内末位 200 的主机（与探针 tcpip_check.ps1 的取法一致）。</summary>
    public const int SuggestedHostOctet = 200;

    /// <summary>
    /// 默认网络模式：TCP/IP 单适配器。实例只挂在本机的虚拟交换机上，TIA 经“Siemens PLCSIM Virtual Ethernet
    /// Adapter”就能搜到并下载；多适配器要把实例映射到一块 TIA 能选的网卡，本机的 Hyper-V“默认开关”不在其中。
    /// </summary>
    public const string DefaultNetworkMode = "TCPIPSingleAdapter";

    /// <summary>虚拟交换机的本机绑定：只允许本机通信，重置和绑定都不需要管理员。</summary>
    public const string LocalBinding = "<Local>";

    public string ApiPath => _api.Location;

    public string? HeldInstanceName => _instance is null ? null : Get(_instance, "Name") as string;

    /// <summary>定位并加载 PLCSIM Advanced API（环境变量可覆盖路径），连到本机 Runtime Manager。</summary>
    public static PlcSimRuntime? TryCreate(out string? error)
    {
        error = null;
        if (!Environment.Is64BitProcess)
        {
            error = "plcsim_api_not_found: PLCSIM Advanced API is x64 only and this process is 32-bit.";
            return null;
        }
        foreach (var path in CandidatePaths())
        {
            if (!File.Exists(path)) continue;
            try
            {
                var api = Assembly.LoadFrom(path);
                var managerType = api.GetType(Ns + "SimulationRuntimeManager", throwOnError: true)!;
                var manager = managerType.GetProperty("LocalRuntimeManagerInstance", BindingFlags.Public | BindingFlags.Static)?.GetValue(null);
                if (manager is null)
                {
                    error = $"plcsim_runtime_unavailable: {ApiDllName} gave no local runtime manager.";
                    return null;
                }
                return new PlcSimRuntime(api, manager);
            }
            catch (Exception ex)
            {
                error = "plcsim_api_load_failed: " + Unwrap(ex).Message;
                return null;
            }
        }
        error = "plcsim_api_not_found: S7-PLCSIM Advanced API not installed (set " + ApiDllEnv + " to override).";
        return null;
    }

    private static IEnumerable<string> CandidatePaths()
    {
        var overridden = Environment.GetEnvironmentVariable(ApiDllEnv);
        if (!string.IsNullOrWhiteSpace(overridden)) yield return overridden;

        var roots = new[]
        {
            Environment.GetFolderPath(Environment.SpecialFolder.CommonProgramFilesX86),
            Environment.GetFolderPath(Environment.SpecialFolder.CommonProgramFiles),
        };
        foreach (var root in roots.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            if (string.IsNullOrEmpty(root)) continue;
            var apiDir = Path.Combine(root, "Siemens", "PLCSIMADV", "API");
            if (!Directory.Exists(apiDir)) continue;
            // 高版本目录优先；无法解析成版本号的排最后。
            foreach (var dir in Directory.GetDirectories(apiDir)
                         .OrderByDescending(dir => Version.TryParse(Path.GetFileName(dir), out var v) ? v : new Version(0, 0))
                         .ThenBy(dir => dir, StringComparer.OrdinalIgnoreCase))
            {
                yield return Path.Combine(dir, ApiDllName);
            }
        }
    }

    // ---------------------------------------------------------------------
    // 状态
    // ---------------------------------------------------------------------

    public PlcSimStatus Describe()
    {
        var status = new PlcSimStatus { Ok = true, ApiPath = _api.Location };
        try
        {
            status.Version = FormatApiVersion(Get(_manager, "Version"));
            status.Available = Get(_manager, "IsRuntimeManagerAvailable") is true;
            status.NetworkMode = Get(_manager, "NetworkMode")?.ToString();
            status.NetInterfaces = ReadNetInterfaces();

            status.RegisteredInstances = ((Array)Get(_manager, "RegisteredInstanceInfo") ?? new object[0]).Cast<object>()
                .Select(info => new PlcSimInstanceInfo
                {
                    Name = Get(info, "Name") as string ?? Get(info, "InstanceName") as string ?? info.ToString() ?? "",
                    Detail = DescribeValue(info),
                })
                .ToList();
            status.HeldInstance = DescribeInstance(_instance, owned: true);
            status.Notes = Diagnose(status);
        }
        catch (Exception ex)
        {
            status.Ok = false;
            status.Error = new ToolError { Code = "plcsim_status_failed", Message = Unwrap(ex).Message };
        }
        return status;
    }

    /// <summary>把已知的两种环境故障翻译成可执行的提示；纯读，不改动任何网络设置。</summary>
    private List<string> Diagnose(PlcSimStatus status)
    {
        var notes = new List<string>();
        if (string.Equals(status.NetworkMode, "Softbus", StringComparison.OrdinalIgnoreCase))
        {
            notes.Add("network_mode_softbus: Softbus 模式不提供 OPC UA 服务器；运行监控需要 TCP/IP 模式，启动实例时会切到单适配器模式。");
        }
        var attached = CountVirtualSwitchWarningsSinceBoot();
        if (attached > 0)
        {
            notes.Add($"virtual_switch_reset_after_boot: 开机时 PLCSIM 虚拟交换机驱动记录了 {attached} 条 “A communication adapter is already attached”"
                      + "（Hyper-V“默认开关”每次开机重建会重置绑定，S7-PLCSIM Advanced 手册 12.3.17）。"
                      + "本机实测：开机后实例上电报 -50 VirtualSwitchMisconfigured，把绑定重置为 <Local> 后恢复；"
                      + "启动实例时会自动做这一步并重试，不需要管理员。"
                      + $"仍失败时在命令提示符里整行粘贴 `{RepairCommand()}`。");
        }
        if (status.HeldInstance is null && status.RegisteredInstances.Count > 0)
        {
            notes.Add("instances_not_owned: 列出的实例由其它进程注册；本 serve 进程退出时只会带走它自己持有的实例。");
        }
        return notes;
    }

    private static int CountVirtualSwitchWarningsSinceBoot()
    {
        try
        {
            // Environment.TickCount 是有符号 32 位，运行超 24.9 天会溢出变负；转 uint 避免构造负 TimeSpan
            var uptimeMs = unchecked((uint)Environment.TickCount);
            var boot = DateTime.Now - TimeSpan.FromMilliseconds(uptimeMs);
            using var log = new EventLog("System", ".", ".");
            var count = 0;
            for (var i = log.Entries.Count - 1; i >= 0; i--)
            {
                var entry = log.Entries[i];
                if (entry.TimeWritten < boot) break;
                if (entry.Source == "plcsimlwf" && entry.EntryType == EventLogEntryType.Warning) count++;
            }
            return count;
        }
        catch
        {
            return 0;
        }
    }

    /// <summary>
    /// 本机网卡及其建议的实例地址。多适配器模式给能当映射目标的网卡建议（PLCSIM 虚拟网卡自身会被 API 拒绝，-32）；
    /// 单适配器 &lt;Local&gt; 下实例经 PLCSIM 虚拟网卡与本机通信，手册 5.2.1 要求它和实例地址在同一子网，所以也给它建议。
    /// </summary>
    private List<PlcSimNetInterface> ReadNetInterfaces()
    {
        var byDescription = NetworkInterface.GetAllNetworkInterfaces()
            .Select(nic => new { nic.Description, Unicast = nic.GetIPProperties().UnicastAddresses })
            .ToList();
        return ((Array)Get(_manager, "NetInterfaces") ?? new object[0]).Cast<object>().Select(info =>
        {
            var entry = new PlcSimNetInterface
            {
                Index = Convert.ToUInt32(Get(info, "interfaceIndex") ?? 0),
                Name = Get(info, "interfaceName") as string ?? "",
                Description = Get(info, "interfaceDescription") as string ?? "",
            };
            var host = byDescription.FirstOrDefault(nic => string.Equals(nic.Description, entry.Description, StringComparison.OrdinalIgnoreCase));
            var ipv4 = host?.Unicast.FirstOrDefault(a => a.Address.AddressFamily == AddressFamily.InterNetwork);
            if (ipv4 is not null && ipv4.IPv4Mask is not null)
            {
                entry.IPv4 = ipv4.Address.ToString();
                entry.PrefixLength = PrefixLengthOf(ipv4.IPv4Mask);
                if (AdapterScore(entry) > 0 || IsVirtualAdapter(entry))
                {
                    entry.SuggestedInstanceIp = SuggestInstanceAddress(entry.IPv4!, entry.PrefixLength.Value);
                    entry.SuggestedMask = ipv4.IPv4Mask.ToString();
                }
            }
            return entry;
        }).ToList();
    }

    /// <summary>PLCSIM 虚拟网卡（Siemens PLCSIM Virtual Ethernet Adapter）：单适配器模式下实例所在的那张网卡。</summary>
    private PlcSimNetInterface? VirtualAdapter() => ReadNetInterfaces().FirstOrDefault(IsVirtualAdapter);

    public static bool IsVirtualAdapter(PlcSimNetInterface entry) => AdapterScore(entry) < 0;

    private PlcSimInstanceInfo? DescribeInstance(object? instance, bool owned)
    {
        if (instance is null) return null;
        var info = new PlcSimInstanceInfo
        {
            Name = Get(instance, "Name") as string ?? "",
            State = Get(instance, "OperatingState")?.ToString() ?? "",
            Article = Get(instance, "ArticleNumber") as string,
            CommunicationInterface = Get(instance, "CommunicationInterface")?.ToString(),
            OwnedByThisProcess = owned,
            IPs = (Get(instance, "ControllerIP") as string[] ?? Array.Empty<string>()).ToList(),
        };
        try
        {
            info.MappingCheck = Invoke(instance, "CheckNetInterfaceMapping")?.ToString();
        }
        catch (Exception ex)
        {
            info.MappingCheck = "failed: " + Unwrap(ex).Message;
        }
        try
        {
            // 第一个接口映射到的 PC 网卡：仿真地址要按它的子网来选。
            if (string.Equals(Get(_manager, "NetworkMode")?.ToString(), DefaultNetworkMode, StringComparison.OrdinalIgnoreCase))
            {
                // 单适配器模式下映射索引不代表网卡（2026-12-06 实测：<Local> 是 0；用过的实例还留着以前
                // 多适配器模式的索引），实例一律经 PLCSIM 虚拟网卡与本机通信，所以直接用它。
                info.MappedAdapter = VirtualAdapter()?.Name;
            }
            else
            {
                var mapped = Convert.ToUInt32(Invoke(instance, "GetNetInterfaceMapping", ParseEnum("EPLCInterface", "IE1")) ?? 0);
                info.MappedAdapter = ReadNetInterfaces()
                    .Where(entry => entry.Index == mapped)
                    .Select(entry => entry.Name)
                    .FirstOrDefault();
            }
        }
        catch
        {
            // Softbus 等不支持映射的模式下读不到映射，属正常。
        }
        return info;
    }

    /// <summary>API 的 Version 是 UInt32（0x00080000 = 8.0.0），按高/中/低字节展开。</summary>
    public static string FormatApiVersion(object? raw)
    {
        try
        {
            var v = Convert.ToUInt64(raw);
            return $"{v >> 16}.{(v >> 8) & 0xff}.{v & 0xff}";
        }
        catch
        {
            return raw?.ToString() ?? "";
        }
    }

    /// <summary>映射网卡子网内的一台主机地址，例如 192.168.100.128/24 → 192.168.100.200（末位八位组替换为 200）。</summary>
    public static string SuggestInstanceAddress(string ipv4, int prefixLength)
    {
        if (prefixLength < 0 || prefixLength > 24 || !IPAddress.TryParse(ipv4, out var address)
            || address.AddressFamily != AddressFamily.InterNetwork)
        {
            // /25 及更长前缀的末位八位组含有网络位，不在这里猜地址。
            return "";
        }
        var b = address.GetAddressBytes();
        b[3] = (byte)SuggestedHostOctet;
        return new IPAddress(b).ToString();
    }

    public static int PrefixLengthOf(IPAddress mask)
    {
        var bytes = mask.GetAddressBytes();
        var bits = 0;
        foreach (var b in bytes)
        {
            var v = b;
            while (v != 0) { bits += v & 1; v >>= 1; }
        }
        return bits;
    }

    /// <summary>
    /// 未指定网卡时的选择。实例只会出现在所选网卡的网络上，所以优先最“本地”的：
    /// Hyper-V“默认开关”(NAT) &gt; host-only 虚拟网卡 &gt; 其它虚拟网卡 &gt; 物理网卡 &gt; VPN/隧道网卡；
    /// PLCSIM 虚拟网卡自身不能作映射目标（实测 -32 WrongCommunicationInterface）。
    /// </summary>
    public static PlcSimNetInterface? PickDefaultAdapter(IEnumerable<PlcSimNetInterface> interfaces) =>
        interfaces
            .Where(entry => !string.IsNullOrEmpty(entry.IPv4) && AdapterScore(entry) > 0)
            .OrderByDescending(AdapterScore)
            .ThenBy(entry => entry.Index)
            .FirstOrDefault();

    public static int AdapterScore(PlcSimNetInterface entry)
    {
        var text = (entry.Name + " " + entry.Description).ToLowerInvariant();
        if (text.Contains("plcsim")) return -1;
        if (text.Contains("default switch")) return 5;
        if (text.Contains("host-only") || text.Contains("hostonly") || text.Contains("vmnet1")) return 4;
        if (text.Contains("wintun") || text.Contains("tunnel") || text.Contains("tap-") || text.Contains("vpn")
            || text.Contains("bluetooth") || text.Contains("loopback"))
        {
            return 0;
        }
        if (text.Contains("hyper-v") || text.Contains("vmware") || text.Contains("virtualbox") || text.Contains("virtual")) return 2;
        return 1;
    }

    // ---------------------------------------------------------------------
    // 实例生命周期
    // ---------------------------------------------------------------------

    public PlcSimOperation Start(PlcSimStartRequest request)
    {
        var clock = Stopwatch.StartNew();
        var result = new PlcSimOperation { Action = "start", RequestedName = request.Name };
        try
        {
            var mode = string.IsNullOrWhiteSpace(request.NetworkMode) ? DefaultNetworkMode : request.NetworkMode!;
            if (!string.Equals(Get(_manager, "NetworkMode")?.ToString(), mode, StringComparison.OrdinalIgnoreCase))
            {
                _manager.GetType().GetProperty("NetworkMode")!.SetValue(_manager, ParseEnum("ENetworkMode", mode));
            }
            result.NetworkMode = Get(_manager, "NetworkMode")?.ToString();

            if (_instance is not null)
            {
                var same = string.Equals(HeldInstanceName, request.Name, StringComparison.OrdinalIgnoreCase);
                if (same && Get(_instance, "OperatingState")?.ToString() != "Off")
                {
                    if (string.Equals(mode, DefaultNetworkMode, StringComparison.OrdinalIgnoreCase))
                    {
                        result.AddressAssignment = PlaceInstanceInAdapterSubnet();
                    }
                    result.Ok = true;
                    result.Reused = true;
                    result.Instance = DescribeInstance(_instance, owned: true);
                    result.Message = "instance already held by this process";
                    result.ElapsedSeconds = Math.Round(clock.Elapsed.TotalSeconds, 1);
                    return result;
                }
                ReleaseInstance();
            }

            _tookOverStaleInstance = false;
            _instance = RegisterInstance(request);
            if (_tookOverStaleInstance) result.Message = "a stale instance of the same name was powered off and replaced";

            if (string.Equals(mode, "TCPIPMultipleAdapter", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrWhiteSpace(request.Adapter))
            {
                Invoke(_instance!, "SetNetInterfaceMapping", ParseEnum("EPLCInterface", "IE1"), request.Adapter!);
                result.Adapter = request.Adapter;
            }

            var powerOn = Invoke(_instance!, "PowerOn")?.ToString() ?? "";
            if (IsVirtualSwitchMisconfigured(powerOn) && string.Equals(mode, DefaultNetworkMode, StringComparison.OrdinalIgnoreCase))
            {
                // 开机后虚拟交换机的绑定失效（本机：Hyper-V“默认开关”每次开机重建）。重置为 <Local> 不需要
                // 管理员，重试一次即可上电；仍失败就按原样报出去。
                result.BindingReset = RebindVirtualSwitch(LocalBindingIndex);
                if (result.BindingReset.Ok) powerOn = Invoke(_instance!, "PowerOn")?.ToString() ?? "";
            }
            if (!string.Equals(powerOn, "OK", StringComparison.OrdinalIgnoreCase))
            {
                result.Code = "plcsim_power_on_" + powerOn;
                result.Message = PowerOnHint(powerOn);
                TryReleaseInstance();
                result.ElapsedSeconds = Math.Round(clock.Elapsed.TotalSeconds, 1);
                return result;
            }

            var deadline = DateTime.UtcNow.AddSeconds(request.BootTimeoutSeconds <= 0 ? 90 : request.BootTimeoutSeconds);
            while (string.Equals(Get(_instance, "OperatingState")?.ToString(), "Booting", StringComparison.OrdinalIgnoreCase)
                   && DateTime.UtcNow < deadline)
            {
                Thread.Sleep(500);
            }

            result.Ok = true;
            result.Instance = DescribeInstance(_instance, owned: true);
            if (string.Equals(mode, DefaultNetworkMode, StringComparison.OrdinalIgnoreCase))
            {
                result.AddressAssignment = PlaceInstanceInAdapterSubnet();
                result.Instance = DescribeInstance(_instance, owned: true);
            }
        }
        catch (Exception ex)
        {
            var baseException = Unwrap(ex);
            result.Code = CodeOf(baseException, "plcsim_start_failed");
            result.Message = baseException.Message;
            TryReleaseInstance();
        }
        result.ElapsedSeconds = Math.Round(clock.Elapsed.TotalSeconds, 1);
        return result;
    }

    /// <summary>run / stop / memoryReset / powerOff / unregister / ipSuite。</summary>
    public PlcSimOperation Operate(string action, string? ip, string? mask, string? gateway)
    {
        var clock = Stopwatch.StartNew();
        var result = new PlcSimOperation { Action = action };
        try
        {
            if (_instance is null)
            {
                result.Code = "plcsim_no_instance";
                result.Message = "no instance is held by this serve process; call /plcsim/start first";
            }
            else
            {
                switch (action)
                {
                    case "run":
                    case "stop":
                    case "memoryReset":
                        Invoke(_instance, char.ToUpperInvariant(action[0]) + action.Substring(1));
                        break;
                    case "powerOff":
                        Invoke(_instance!, "PowerOff");
                        break;
                    case "unregister":
                        ReleaseInstance();
                        break;
                    case "ipSuite":
                        if (string.IsNullOrWhiteSpace(ip))
                        {
                            result.Code = "plcsim_ip_required";
                            result.Message = "ipSuite needs ip (mask defaults to 255.255.255.0, gateway to 0.0.0.0)";
                            break;
                        }
                        // SIPSuite4(string ip, string mask, string gateway) 以字符串构造，字节序由 API 自己处理。
                        Invoke(_instance!, "SetIPSuite", (object)0u, BuildSuite(ip!, mask ?? "255.255.255.0", gateway ?? "0.0.0.0"), (object)false);
                        break;
                    default:
                        result.Code = "plcsim_unknown_action";
                        result.Message = $"unknown action '{action}'";
                        break;
                }
                if (result.Code is null)
                {
                    result.Ok = true;
                    result.Instance = DescribeInstance(_instance, owned: true);
                }
            }
        }
        catch (Exception ex)
        {
            var baseException = Unwrap(ex);
            result.Code = CodeOf(baseException, "plcsim_" + action + "_failed");
            result.Message = baseException.Message;
        }
        result.ElapsedSeconds = Math.Round(clock.Elapsed.TotalSeconds, 1);
        return result;
    }

    // ---------------------------------------------------------------------
    // 实例地址（单适配器模式）
    // ---------------------------------------------------------------------

    private object BuildSuite(string ip, string mask, string gateway)
    {
        // 必须用字符串构造 SIPSuite4(ip, mask, gateway)：逐字段拼结构体时掩码可能仍是 0.0.0.0，
        // TCP/IP 模式下 API 会静默忽略这种地址套（2026-12-06 实测，PowerShell 探测脚本踩过）。
        var suiteType = _api.GetType(Ns + "SIPSuite4", throwOnError: true)!;
        return Activator.CreateInstance(suiteType, ip, mask, gateway)!;
    }

    /// <summary>
    /// 没下载过工程的实例在 TCP/IP 模式下没有地址（0.0.0.0），TIA 里只能按 MAC 选中它下载，而 Openness 的
    /// Download 只接受 IP。所以先把它放进 PLCSIM 虚拟网卡的子网（手册 5.2.1：虚拟网卡必须和实例地址在同一
    /// 子网），网关下载时再把工程里的 CPU 地址临时改成同一个地址。已有地址的实例不动。
    /// 返回一句话说明；不需要处理时返回 null。
    /// </summary>
    private string? PlaceInstanceInAdapterSubnet()
    {
        var adapter = VirtualAdapter();
        var suggested = adapter is null ? "" : SuggestInstanceAddress(adapter.IPv4 ?? "", adapter.PrefixLength ?? -1);
        if (string.IsNullOrEmpty(suggested)) return null;
        var mask = adapter!.SuggestedMask ?? "255.255.0.0";
        if (HasAddressInSubnet(_instance, adapter.IPv4 ?? "", adapter.PrefixLength ?? -1)) return null;
        Invoke(_instance!, "SetIPSuite", (object)0u, BuildSuite(suggested!, mask, "0.0.0.0"), (object)false);
        var applied = HasAddress(_instance) ? null : " SetIPSuite returned without an error but the instance still has no address.";
        return $"instance address {suggested}/{mask} assigned below '{adapter.Name}'" + applied;
    }

    private static bool HasAddress(object? instance) =>
        (Get(instance, "ControllerIP") as string[] ?? Array.Empty<string>())
        .Any(ip => !string.IsNullOrWhiteSpace(ip) && ip != "0.0.0.0");

    private static bool HasAddressInSubnet(object? instance, string adapterIp, int prefixLength)
    {
        var ips = Get(instance, "ControllerIP") as string[] ?? Array.Empty<string>();
        if (!IPAddress.TryParse(adapterIp, out var adapterAddr) || prefixLength is <= 0 or > 32)
        {
            return ips.Any(ip => !string.IsNullOrWhiteSpace(ip) && ip != "0.0.0.0");
        }
        var maskInt = prefixLength == 32 ? uint.MaxValue : ~(uint.MaxValue >> prefixLength);
        var aBytes = adapterAddr.GetAddressBytes();
        var aVal = ((uint)aBytes[0] << 24) | ((uint)aBytes[1] << 16) | ((uint)aBytes[2] << 8) | aBytes[3];
        foreach (var raw in ips)
        {
            if (string.IsNullOrWhiteSpace(raw) || raw == "0.0.0.0") continue;
            if (!IPAddress.TryParse(raw, out var instAddr)) continue;
            var iBytes = instAddr.GetAddressBytes();
            var iVal = ((uint)iBytes[0] << 24) | ((uint)iBytes[1] << 16) | ((uint)iBytes[2] << 8) | iBytes[3];
            if ((aVal & maskInt) == (iVal & maskInt)) return true;
        }
        return false;
    }

    /// <summary>
    /// 注册实例；同名实例已存在时接管它。-5 AlreadyExists 多半是上一个 serve 进程被强制结束后留下的
    /// （devctl down 是 taskkill /F，进程来不及释放实例），按名字接上去断电注销，再注册一次。
    /// </summary>
    private object RegisterInstance(PlcSimStartRequest request)
    {
        try
        {
            return Register();
        }
        catch (Exception ex) when (string.Equals(CodeOf(Unwrap(ex), ""), "plcsim_AlreadyExists", StringComparison.OrdinalIgnoreCase))
        {
            var stale = Invoke(_manager, "CreateInterface", request.Name);
            try
            {
                if (!string.Equals(Get(stale, "OperatingState")?.ToString(), "Off", StringComparison.OrdinalIgnoreCase))
                    Invoke(stale, "PowerOff");
            }
            catch { /* 已经断电或已经不存在 */ }
            Invoke(stale, "UnregisterInstance");
            _tookOverStaleInstance = true;
            return Register();
        }

        object Register() => string.IsNullOrWhiteSpace(request.Article)
            ? Invoke(_manager, "RegisterInstance", request.Name)
            : Invoke(_manager, "RegisterInstance", request.Article!, request.Name);
    }

    // ---------------------------------------------------------------------
    // 连接诊断（TIA 报 Connect to module failed 时）
    // ---------------------------------------------------------------------

    /// <summary>
    /// 从 PLCSIM 虚拟网卡直接连实例，看它断在哪一步。TIA 的 Connect to module failed 太笼统：2026-12-06 实测，
    /// 实例能被搜到、TCP 和 ISO 连接正常，却在 S7 通信协商或工程读模块识别信息（SZL）时复位连接（断点随实例
    /// 状态前后移动）——那是仿真器一侧的问题，和工程、地址、内存无关，要和“地址不在同一子网”区分开。
    /// </summary>
    public PlcSimConnectionDiagnosis DiagnoseConnection(int port = 102, int timeoutMs = 4000)
    {
        var diagnosis = new PlcSimConnectionDiagnosis();
        try
        {
            var held = DescribeInstance(_instance, owned: true);
            diagnosis.AdapterIp = VirtualAdapter()?.IPv4;
            diagnosis.InstanceIp = (held?.IPs ?? new List<string>()).FirstOrDefault(ip => !string.IsNullOrWhiteSpace(ip) && ip != "0.0.0.0");
            if (held is null || diagnosis.AdapterIp is null || diagnosis.InstanceIp is null)
            {
                diagnosis.Stage = "not_testable";
                diagnosis.Message = "实例或 PLCSIM 虚拟网卡没有 IPv4 地址，无法从本机直接连实例。";
                return diagnosis;
            }
            diagnosis.Port = port;
            diagnosis.Stage = ProbeInstance(diagnosis.AdapterIp, diagnosis.InstanceIp, port, timeoutMs);
            diagnosis.Ok = diagnosis.Stage == "answering";
            diagnosis.Message = ConnectionDiagnosisText(diagnosis);
            return diagnosis;
        }
        catch (Exception ex)
        {
            diagnosis.Stage = "probe_failed";
            diagnosis.Message = "连接诊断没有做成：" + Unwrap(ex).Message;
            return diagnosis;
        }
    }

    /// <summary>一次连接走到底：TCP → ISO 连接确认 → S7 协商 → 读 SZL。返回第一个没走通的环节，全通返回 answering。</summary>
    public static string ProbeInstance(string adapterIp, string instanceIp, int port, int timeoutMs)
    {
        // 套接字绑在 PLCSIM 虚拟网卡上：主机的路由表会把实例地址指到别的网卡（实测 10051 网络不可达）。
        using var client = new TcpClient(new IPEndPoint(IPAddress.Parse(adapterIp), 0)) { ReceiveTimeout = timeoutMs, SendTimeout = timeoutMs };
        try
        {
            var pending = client.BeginConnect(instanceIp, port, null, null);
            if (!pending.AsyncWaitHandle.WaitOne(timeoutMs)) return "unreachable";
            client.EndConnect(pending);
        }
        catch (SocketException)
        {
            return "unreachable";
        }
        var stream = client.GetStream();
        var stage = RoundTrip(stream, ConnectionRequest(0x0100, 0x0101), reply => reply.Length >= 6 && reply[5] == 0xD0, "iso");
        if (stage != "ok") return stage;
        stage = RoundTrip(stream, S7Job(SetupCommunication(), 1), reply => reply.Length >= 19 && reply[8] == 0x03, "s7");
        if (stage != "ok") return stage;
        stage = RoundTrip(stream, S7Job(ReadSzl(0x0011, 1), 2), reply => reply.Length >= 19 && reply[8] == 0x03, "identification");
        return stage == "ok" ? "answering" : stage;
    }

    /// <summary>发一条请求、收一条应答：应答通过检查返回 ok，应答不对返回 &lt;环节&gt;_refused，对端复位连接返回 &lt;环节&gt;_reset。</summary>
    private static string RoundTrip(NetworkStream stream, byte[] request, Func<byte[], bool> check, string stage)
    {
        try
        {
            stream.Write(request, 0, request.Length);
            var buffer = new byte[2048];
            var read = stream.Read(buffer, 0, buffer.Length);
            return read > 0 && check(buffer.Take(read).ToArray()) ? "ok" : stage + "_refused";
        }
        catch (IOException)
        {
            // 对端复位连接（RST）在 .NET 里是 IOException。
            return stage + "_reset";
        }
    }

    /// <summary>TPKT + COTP CR：目标 TSAP（0 号机架 1 号槽即 0x0101），源 TSAP，TPDU 长度 1024。</summary>
    internal static byte[] ConnectionRequest(ushort localTsap, ushort remoteTsap)
    {
        var cotp = new byte[] { 0xE0, 0x00, 0x00, 0x00, 0x01, 0x00, 0xC0, 0x01, 0x0A, 0xC1, 0x02, 0x00, 0x00, 0xC2, 0x02, 0x00, 0x00 };
        cotp[11] = (byte)(localTsap >> 8);
        cotp[12] = (byte)localTsap;
        cotp[15] = (byte)(remoteTsap >> 8);
        cotp[16] = (byte)remoteTsap;
        return Tpdu(cotp);
    }

    /// <summary>S7 通信协商（功能 0xF0）：1 个 PDU，长度 960。</summary>
    internal static byte[] SetupCommunication() => new byte[] { 0xF0, 0x00, 0x00, 0x01, 0x03, 0xC0 };

    /// <summary>读 SZL 请求的参数：功能 0x00/0x01，返回长度 0x12 0x08，SZL 号，索引。</summary>
    internal static byte[] ReadSzl(ushort szlId, ushort index) =>
        new byte[] { 0x00, 0x01, 0x12, 0x08, (byte)(szlId >> 8), (byte)szlId, (byte)(index >> 8), (byte)index };

    /// <summary>S7 请求（Job）：协议号 0x32，PDU 引用，参数长度，数据长度 0；外面套 COTP DT 和 TPKT。</summary>
    internal static byte[] S7Job(byte[] parameter, ushort pduReference)
    {
        var s7 = new byte[10 + parameter.Length];
        s7[0] = 0x32;
        s7[1] = 0x01;
        s7[4] = (byte)(pduReference >> 8);
        s7[5] = (byte)pduReference;
        s7[6] = (byte)(parameter.Length >> 8);
        s7[7] = (byte)parameter.Length;
        parameter.CopyTo(s7, 10);
        return Tpdu(new byte[] { 0x02, 0xF0, 0x80 }.Concat(s7).ToArray());
    }

    /// <summary>TPKT 头（版本、保留、总长度）+ COTP 长度指示 + COTP 本体。</summary>
    private static byte[] Tpdu(byte[] cotp)
    {
        var tpkt = new byte[5 + cotp.Length];
        tpkt[0] = 0x03;
        tpkt[2] = (byte)(tpkt.Length >> 8);
        tpkt[3] = (byte)tpkt.Length;
        tpkt[4] = (byte)cotp.Length;
        cotp.CopyTo(tpkt, 5);
        return tpkt;
    }

    /// <summary>实例在连接建立途中复位连接时的结论与处理办法（断在哪一步会随实例状态前后移动）。</summary>
    private const string SimulatorSideHint = "TCP 和 ISO 连接都正常，实例还没收到任何工程数据就断开，问题在仿真器一侧，不是 IP 子网或工程编译结果的问题。"
                                             + "可依次尝试：按 S7-PLCSIM Advanced 手册 4.1.2，把 C:\\Program Files\\Common Files\\Siemens\\PLCSIMADV\\Drivers、"
                                             + "C:\\Program Files (x86)\\Common Files\\Siemens\\PLCSIMADV、C:\\Program Files (x86)\\SIEMENS\\Automation\\PLCSIMADV\\bin "
                                             + "加入杀毒软件 / ATP 的排除项（需要管理员）；修复或重装 S7-PLCSIM Advanced；"
                                             + "在博途界面里对同一个实例手动下载一次，看 TIA 给出的详细错误。";

    public static string ConnectionDiagnosisText(PlcSimConnectionDiagnosis diagnosis) => diagnosis.Stage switch
    {
        "unreachable" => $"从 PLCSIM 虚拟网卡（{diagnosis.AdapterIp}）连不到实例 {diagnosis.InstanceIp}：实例地址要和虚拟网卡在同一子网（S7-PLCSIM Advanced 手册 5.2.1），或虚拟交换机绑定不在 <Local>。",
        "iso_refused" or "iso_reset" => $"TCP 能连上实例 {diagnosis.InstanceIp}，但它不接受 ISO-on-TCP 连接。",
        "s7_refused" => $"ISO 连接成功，实例 {diagnosis.InstanceIp} 不应答 S7 通信协商。",
        "s7_reset" => $"实例 {diagnosis.InstanceIp} 在 S7 通信协商时复位了连接，TIA 因此报 Connect to module failed。" + SimulatorSideHint,
        "identification_reset" => $"实例 {diagnosis.InstanceIp} 在工程读取模块识别信息（SZL）时复位了连接，TIA 因此报 Connect to module failed。" + SimulatorSideHint,
        "identification_refused" => $"实例 {diagnosis.InstanceIp} 拒绝读取模块识别信息（SZL），TIA 因此报 Connect to module failed；问题在仿真器一侧。",
        "answering" => $"实例 {diagnosis.InstanceIp} 对连接、S7 协商和识别读取都有应答，连接失败的原因不在实例。",
        _ => diagnosis.Message ?? diagnosis.Stage,
    };

    /// <summary>API 约定的本机绑定：SetNetInterfaceBindings(0) 只允许本机通信。</summary>
    public const uint LocalBindingIndex = 0;

    /// <summary>PowerOn 的返回码是一段文本（"Error Code: -50, VirtualSwitchMisconfigured"），不是异常。</summary>
    public static bool IsVirtualSwitchMisconfigured(string powerOn) =>
        powerOn.Replace(" ", "").EndsWith("VirtualSwitchMisconfigured", StringComparison.OrdinalIgnoreCase);

    /// <summary>
    /// 提示里给出的修复命令，整行粘贴进命令提示符即可执行。exe 不在 PATH 上，而管理员终端默认在
    /// C:\Windows\System32，所以必须是完整路径；网卡参数只能写两个连字符的 --adapter，命令行不认 -Adapter。
    /// </summary>
    public static string RepairCommand(string? adapter = null)
    {
        using var process = Process.GetCurrentProcess();
        var exe = process.MainModule?.FileName;
        var command = (exe is null ? "TiaOpenness.Server.exe" : "\"" + exe + "\"") + " plcsim-repair";
        return string.IsNullOrWhiteSpace(adapter) ? command : command + " --adapter \"" + adapter!.Trim() + "\"";
    }

    /// <summary>
    /// 手册 12.3.17 的 API 修复：先把通信适配器切回本地（无参 SetNetInterfaceBindings = &lt;Local&gt;），
    /// 再绑定到一块网卡。绑定调用只在 TCP/IP 模式下存在（Softbus 下是 -19 NotSupported），所以先切到单适配器
    /// 模式、做完再切回去。不指定网卡就是 &lt;Local&gt;，不需要管理员；指定网卡才需要，不是管理员时明确返回
    /// administrator_required。
    /// </summary>
    public PlcSimOperation RepairVirtualSwitchBinding(string? adapter)
    {
        var clock = Stopwatch.StartNew();
        var result = new PlcSimOperation { Action = "repairVirtualSwitch" };
        try
        {
            var named = !string.IsNullOrWhiteSpace(adapter);
            var target = named
                ? Describe().NetInterfaces.FirstOrDefault(entry => string.Equals(entry.Name, adapter, StringComparison.OrdinalIgnoreCase)
                                                                 || entry.Name.IndexOf(adapter!, StringComparison.OrdinalIgnoreCase) >= 0)
                : null;
            if (named && target is null)
            {
                result.Code = "plcsim_adapter_not_found";
                result.Message = $"no PC adapter matches '{adapter}'";
                return result;
            }
            if (target is not null && !IsAdministrator())
            {
                result.Code = "administrator_required";
                result.Message = "把 PLCSIM 虚拟交换机绑定到网卡需要管理员：请在以管理员身份打开的命令提示符里执行 " + RepairCommand(adapter) + "。";
                return result;
            }

            var previous = Get(_manager, "NetworkMode")?.ToString() ?? "";
            var restore = previous is "Softbus" or "TCPIPMultipleAdapter";
            SetNetworkMode(DefaultNetworkMode);
            try
            {
                result.BindingReset = RebindVirtualSwitch(target?.Index ?? LocalBindingIndex);
            }
            finally
            {
                if (restore) SetNetworkMode(previous);
            }
            if (!result.BindingReset.Ok)
            {
                result.Code = "plcsim_repair_failed";
                result.Message = result.BindingReset.Message;
                return result;
            }
            result.Ok = true;
            result.Adapter = target?.Name ?? LocalBinding;
            result.Message = target is null
                ? "PLCSIM 虚拟交换机已重置为 <Local>（只允许本机通信）；再试一次下载。"
                : "PLCSIM 虚拟交换机已重新绑定到 " + target.Name + "；再试一次下载。";
        }
        catch (Exception ex)
        {
            var baseException = Unwrap(ex);
            result.Code = CodeOf(baseException, "plcsim_repair_failed");
            result.Message = baseException.Message;
        }
        result.ElapsedSeconds = Math.Round(clock.Elapsed.TotalSeconds, 1);
        return result;
    }

    /// <summary>先切回 &lt;Local&gt; 再绑定到给定网卡。本机绑定不需要管理员，绑到真实网卡才需要（否则 -59 AccessDenied）。</summary>
    private PlcSimBindingReset RebindVirtualSwitch(uint index)
    {
        try
        {
            Invoke(_manager, "ResetNetInterfaceBindings");
            Invoke(_manager, "SetNetInterfaceBindings", (object)index);
            return new PlcSimBindingReset { Ok = true, Message = index == LocalBindingIndex ? "已重置为 <Local>" : "已绑定到网卡 " + index };
        }
        catch (Exception ex)
        {
            return new PlcSimBindingReset { Message = Unwrap(ex).Message };
        }
    }

    private void SetNetworkMode(string mode)
    {
        _manager.GetType().GetProperty("NetworkMode")!.SetValue(_manager, ParseEnum("ENetworkMode", mode));
    }

    private static bool IsAdministrator() =>
        new System.Security.Principal.WindowsPrincipal(System.Security.Principal.WindowsIdentity.GetCurrent())
            .IsInRole(System.Security.Principal.WindowsBuiltInRole.Administrator);

    /// <summary>读取一个标签（只读）。dataType 指定按类型读取，缺省返回原始联合里的全部字段。</summary>
    public PlcSimReadResult Read(string tag, string? dataType)
    {
        var result = new PlcSimReadResult { Tag = tag };
        try
        {
            if (_instance is null)
            {
                result.Code = "plcsim_no_instance";
                result.Message = "no instance is held by this serve process";
                return result;
            }
            if (string.IsNullOrWhiteSpace(tag))
            {
                result.Code = "plcsim_tag_required";
                return result;
            }
            if (!string.IsNullOrWhiteSpace(dataType))
            {
                var method = TypedRead(dataType!);
                result.Value = Invoke(_instance!, method, tag);
                result.DataType = dataType;
                result.Ok = true;
                return result;
            }
            var value = Invoke(_instance!, "Read", tag);
            result.DataType = value is null ? null : Get(value, "Type")?.ToString();
            result.Raw = value is null ? null : DescribeValue(value);
            result.Value = value is null ? null : PickValue(value, result.DataType);
            result.Ok = true;
        }
        catch (Exception ex)
        {
            var baseException = Unwrap(ex);
            result.Code = CodeOf(baseException, "plcsim_read_failed");
            result.Message = baseException.Message;
        }
        return result;
    }

    /// <summary>类型化读取方法；写方法刻意不在表内（运行监控只读）。</summary>
    private static string TypedRead(string dataType) => dataType.ToLowerInvariant() switch
    {
        "bool" => "ReadBool",
        "int8" => "ReadInt8",
        "int16" => "ReadInt16",
        "int32" => "ReadInt32",
        "int64" => "ReadInt64",
        "uint8" => "ReadUInt8",
        "uint16" => "ReadUInt16",
        "uint32" => "ReadUInt32",
        "uint64" => "ReadUInt64",
        "real" or "float" => "ReadFloat",
        "lreal" or "double" => "ReadDouble",
        "string" or "wstring" => "ReadWString",
        _ => throw new NotSupportedException($"dataType '{dataType}' is not readable"),
    };

    private static object? PickValue(object value, string? type)
    {
        if (string.IsNullOrEmpty(type)) return null;
        var field = type switch
        {
            "Bool" => "Bool", "Int8" => "Int8", "Int16" => "Int16", "Int32" => "Int32", "Int64" => "Int64",
            "UInt8" => "UInt8", "UInt16" => "UInt16", "UInt32" => "UInt32", "UInt64" => "UInt64",
            "Float" => "Float", "Double" => "Double", "Char" => "Char", "WChar" => "WChar",
            "String" or "WString" => "WString",
            _ => null,
        };
        if (field is null) return null;
        var picked = Get(value, field);
        if (picked is null && field == "WString") picked = Get(value, "String");
        return picked;
    }

    private Dictionary<string, object?> DescribeValue(object value)
    {
        var type = value.GetType();
        return type.GetMembers(BindingFlags.Public | BindingFlags.Instance)
            .Where(m => m.MemberType is MemberTypes.Field or MemberTypes.Property)
            .GroupBy(m => m.Name)
            .ToDictionary(g => g.Key, g => Get(value, g.Key));
    }

    private void TryReleaseInstance()
    {
        try { ReleaseInstance(); } catch { /* 尽力清理 */ }
    }

    private void ReleaseInstance()
    {
        if (_instance is null) return;
        try
        {
            if (!string.Equals(Get(_instance, "OperatingState")?.ToString(), "Off", StringComparison.OrdinalIgnoreCase))
                Invoke(_instance!, "PowerOff");
        }
        catch { /* 已断电或已不存在 */ }
        try { Invoke(_instance!, "UnregisterInstance"); }
        catch { /* 已注销或已不存在 */ }
        _instance = null;
    }

    /// <summary>把 PowerOn / CheckNetInterfaceMapping 的返回码翻译成原因与处理办法。</summary>
    public static string PowerOnHint(string code)
    {
        if (IsVirtualSwitchMisconfigured(code))
        {
            return "-50 VirtualSwitchMisconfigured：PLCSIM 虚拟交换机的网卡绑定失效（Hyper-V“默认开关”开机重建所致，手册 12.3.17）。"
                   + "单适配器模式下启动时会自动重置为 <Local> 并重试，到这里说明重试也失败了：以管理员身份在命令提示符里执行 "
                   + RepairCommand() + "，或在 PLCSIM Advanced 界面把通信适配器切到 <Local>。";
        }
        if (code.Replace(" ", "").EndsWith("AccessDenied", StringComparison.OrdinalIgnoreCase))
        {
            return "-59 AccessDenied：把虚拟交换机绑到网卡需要管理员权限。本机调试用 <Local> 绑定（网关默认，不需要管理员）；"
                   + "要让其它电脑访问实例，以管理员身份执行 " + RepairCommand("<网卡名>") + "。";
        }
        return "PowerOn 返回 " + code;
    }

    private static string CodeOf(Exception exception, string fallback)
    {
        var property = exception.GetType().GetProperty("RuntimeErrorCode");
        if (property is null) return fallback;
        var code = property.GetValue(exception)?.ToString() ?? "";
        return code.Length == 0 ? fallback : "plcsim_" + code;
    }

    private object ParseEnum(string enumName, string valueName) =>
        Enum.Parse(_api.GetType(Ns + enumName, throwOnError: true)!, valueName, ignoreCase: true);

    private static object? Get(object? obj, string name)
    {
        if (obj is null) return null;
        var flags = BindingFlags.Public | BindingFlags.Instance;
        return obj.GetType().GetProperty(name, flags)?.GetValue(obj)
               ?? obj.GetType().GetField(name, flags)?.GetValue(obj);
    }

    private static object? Invoke(object target, string method, params object[] args)
    {
        var info = target.GetType()
            .GetMethods(BindingFlags.Instance | BindingFlags.Public)
            .Where(m => m.Name == method && m.GetParameters().Length == args.Length)
            .FirstOrDefault(m => m.GetParameters().Zip(args, (p, a) => a is null || p.ParameterType.IsInstanceOfType(a)).All(ok => ok))
            ?? throw new MissingMethodException(target.GetType().FullName, method + "/" + args.Length);
        return info.Invoke(target, args);
    }

    public static Exception Unwrap(Exception exception)
    {
        var current = exception;
        while (current is TargetInvocationException { InnerException: not null } && current.InnerException is not null)
            current = current.InnerException;
        return current;
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        TryReleaseInstance();
    }
}

// -------------------------------------------------------------------------
// 供 gateway / 诊断使用的数据结构（camelCase JSON）
// -------------------------------------------------------------------------

public sealed class PlcSimStatus
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("apiPath")]
    public string ApiPath { get; set; } = "";

    [JsonPropertyName("version")]
    public string? Version { get; set; }

    [JsonPropertyName("available")]
    public bool Available { get; set; }

    [JsonPropertyName("networkMode")]
    public string? NetworkMode { get; set; }

    [JsonPropertyName("heldInstance")]
    public PlcSimInstanceInfo? HeldInstance { get; set; }

    [JsonPropertyName("registeredInstances")]
    public List<PlcSimInstanceInfo> RegisteredInstances { get; set; } = new();

    [JsonPropertyName("netInterfaces")]
    public List<PlcSimNetInterface> NetInterfaces { get; set; } = new();

    /// <summary>未指定网卡时 start 会使用的那一块。</summary>
    [JsonPropertyName("defaultAdapter")]
    public string? DefaultAdapter { get; set; }

    /// <summary>已识别的环境问题与修复办法（需要管理员时明确写出）。</summary>
    [JsonPropertyName("notes")]
    public List<string> Notes { get; set; } = new();

    [JsonPropertyName("error")]
    public ToolError? Error { get; set; }
}

public sealed class PlcSimInstanceInfo
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("state")]
    public string State { get; set; } = "";

    [JsonPropertyName("ips")]
    public List<string> IPs { get; set; } = new();

    [JsonPropertyName("article")]
    public string? Article { get; set; }

    [JsonPropertyName("communicationInterface")]
    public string? CommunicationInterface { get; set; }

    [JsonPropertyName("mappingCheck")]
    public string? MappingCheck { get; set; }

    /// <summary>实例第一个接口映射到的 PC 网卡名；仿真地址应取该网卡子网内的地址。</summary>
    [JsonPropertyName("mappedAdapter")]
    public string? MappedAdapter { get; set; }

    [JsonPropertyName("ownedByThisProcess")]
    public bool OwnedByThisProcess { get; set; }

    [JsonPropertyName("detail")]
    public Dictionary<string, object?>? Detail { get; set; }
}

public sealed class PlcSimNetInterface
{
    [JsonPropertyName("index")]
    public uint Index { get; set; }

    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("description")]
    public string Description { get; set; } = "";

    [JsonPropertyName("ipv4")]
    public string? IPv4 { get; set; }

    [JsonPropertyName("prefixLength")]
    public int? PrefixLength { get; set; }

    [JsonPropertyName("suggestedInstanceIp")]
    public string? SuggestedInstanceIp { get; set; }

    [JsonPropertyName("suggestedMask")]
    public string? SuggestedMask { get; set; }
}

public sealed class PlcSimOperation
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("action")]
    public string Action { get; set; } = "";

    [JsonPropertyName("code")]
    public string? Code { get; set; }

    [JsonPropertyName("message")]
    public string? Message { get; set; }

    [JsonPropertyName("requestedName")]
    public string? RequestedName { get; set; }

    [JsonPropertyName("reused")]
    public bool Reused { get; set; }

    [JsonPropertyName("networkMode")]
    public string? NetworkMode { get; set; }

    [JsonPropertyName("adapter")]
    public string? Adapter { get; set; }

    [JsonPropertyName("instance")]
    public PlcSimInstanceInfo? Instance { get; set; }

    /// <summary>已识别的环境问题与对应的处理办法（由状态诊断给出）。</summary>
    [JsonPropertyName("environmentNotes")]
    public List<string>? EnvironmentNotes { get; set; }

    /// <summary>虚拟交换机绑定失效后自动重置的结果；Ok=false 时 Message 是被拒的原因（通常是 -59 AccessDenied）。</summary>
    [JsonPropertyName("bindingReset")]
    public PlcSimBindingReset? BindingReset { get; set; }

    /// <summary>单适配器模式启动时给没有地址的实例分配的地址（及所在网卡）；不需要分配时为 null。</summary>
    [JsonPropertyName("addressAssignment")]
    public string? AddressAssignment { get; set; }

    [JsonPropertyName("elapsedSeconds")]
    public double ElapsedSeconds { get; set; }
}

public sealed class PlcSimBindingReset
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("message")]
    public string Message { get; set; } = "";
}

/// <summary>TIA 报 Connect to module failed 时，从 PLCSIM 虚拟网卡直接连实例的诊断结果。</summary>
public sealed class PlcSimConnectionDiagnosis
{
    /// <summary>实例对连接、S7 协商和识别读取都有应答时为 true。</summary>
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    /// <summary>unreachable | iso_refused / iso_reset | s7_refused / s7_reset | identification_refused / identification_reset | answering | not_testable | probe_failed</summary>
    [JsonPropertyName("stage")]
    public string Stage { get; set; } = "";

    [JsonPropertyName("message")]
    public string? Message { get; set; }

    [JsonPropertyName("adapterIp")]
    public string? AdapterIp { get; set; }

    [JsonPropertyName("instanceIp")]
    public string? InstanceIp { get; set; }

    [JsonPropertyName("port")]
    public int Port { get; set; }
}

public sealed class PlcSimReadResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("tag")]
    public string Tag { get; set; } = "";

    [JsonPropertyName("value")]
    public object? Value { get; set; }

    [JsonPropertyName("dataType")]
    public string? DataType { get; set; }

    [JsonPropertyName("raw")]
    public Dictionary<string, object?>? Raw { get; set; }

    [JsonPropertyName("code")]
    public string? Code { get; set; }

    [JsonPropertyName("message")]
    public string? Message { get; set; }
}

public sealed class PlcSimStartRequest
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "af_plcsim";

    /// <summary>订货号（不带固件后缀），如 6ES7 511-1AK01-0AB0；空 = 通用 S7-1500 实例。</summary>
    [JsonPropertyName("article")]
    public string? Article { get; set; }

    [JsonPropertyName("networkMode")]
    public string? NetworkMode { get; set; }

    /// <summary>多适配器模式下实例第一个接口映射到的 PC 网卡名；空 = 不映射。</summary>
    [JsonPropertyName("adapter")]
    public string? Adapter { get; set; }

    [JsonPropertyName("bootTimeoutSeconds")]
    public int BootTimeoutSeconds { get; set; } = 90;

    public static PlcSimStartRequest FromJson(JsonElement root)
    {
        var request = new PlcSimStartRequest();
        if (root.ValueKind != JsonValueKind.Object) return request;
        request.Name = GetString(root, "name") ?? request.Name;
        request.Article = GetString(root, "article");
        request.NetworkMode = GetString(root, "networkMode");
        request.Adapter = GetString(root, "adapter");
        if (root.TryGetProperty("bootTimeoutSeconds", out var seconds) && seconds.TryGetInt32(out var value))
            request.BootTimeoutSeconds = value;
        return request;
    }

    private static string? GetString(JsonElement root, string name) =>
        root.TryGetProperty(name, out var el) && el.ValueKind == JsonValueKind.String ? el.GetString() : null;
}
