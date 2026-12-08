using System.Collections;
using System.Diagnostics;
using System.Linq.Expressions;
using System.Reflection;
using System.Text.Json;
using System.Text.Json.Serialization;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>
/// 下载与在线（纯反射）。Openness V19 实测（2026-12-05 探针）：
///  - <c>DownloadProvider</c> / <c>OnlineProvider</c> 挂在 CPU 设备项上，不在 <c>PlcSoftware</c> 上；
///  - 下载目标只能是目标接口（ConfigurationTargetInterface）或其下的地址（ConfigurationAddress）。
///    把扫描得到的 AccessibleDevice 交给 Download 会让 Portal 内部 InvalidCastException，
///    整个 Openness 会话以 NonRecoverableException 结束；
///  - CPU 的 IP 地址是 PROFINET 接口 <c>NetworkInterface.Nodes</c> 的 Address / SubnetMask 属性，
///    既不在设备项属性里，V19 也没有 DeviceItemAttributesServiceProvider；
///  - OPC UA 开关是 "OPC UA_1" 子项的 OpcUaServer；OpcUaPurchasedLicense 必须等于
///    OpcUaRequiredLicense，否则硬件编译报许可不足。
/// 下载必须由人触发：<c>confirm</c> 不为 true 的请求一律拒绝。
/// </summary>
public static class OnlineService
{
    private const string SoftwareContainerTypeName = "Siemens.Engineering.HW.Features.SoftwareContainer";
    private const string NetworkInterfaceTypeName = "Siemens.Engineering.HW.Features.NetworkInterface";
    private const string DownloadProviderTypeName = "Siemens.Engineering.Download.DownloadProvider";
    private const string DownloadOptionsTypeName = "Siemens.Engineering.Download.DownloadOptions";
    private const string ICompilableTypeName = "Siemens.Engineering.Compiler.ICompilable";

    /// <summary>下载前问题 → 选择项（Portal 提示 StopAll / StartModule / AcceptAll / Overwrite 等）。</summary>
    private static readonly Dictionary<string, string> FixedSelections = new(StringComparer.Ordinal)
    {
        ["StopModules"] = "StopAll",
        ["StopHSystemOrModule"] = "StopModule",
        ["StartModules"] = "StartModule",
        ["StartBackupModules"] = "StartModule",
        ["DifferentTargetConfiguration"] = "AcceptAll",
        ["OverwriteSystemData"] = "Overwrite",
    };

    // ---------------------------------------------------------------------
    // 独占访问（UI 冻结）
    // ---------------------------------------------------------------------

    /// <summary>
    /// FastWriteback.cs 是冻结的存量链文件（tests/fixtures/greenfield/legacy_baseline.json 的 sha256 基线），
    /// 不能为调试闭环把它的私有方法改成 internal。独占租约又是整个 Portal 会话唯一的 UI 冻结状态，
    /// 另写一份会和极速回写互相踩，所以经反射调用同一份实现。
    /// </summary>
    private static (object? Lease, string? SkipReason) AcquireExclusiveAccess(TiaConnection connection, string reason)
    {
        var acquire = typeof(FastWriteback).GetMethod("TryAcquireExclusiveAccess", BindingFlags.Static | BindingFlags.NonPublic)
                      ?? throw new InvalidOperationException("FastWriteback.TryAcquireExclusiveAccess not found");
        return ((object? Lease, string? SkipReason))acquire.Invoke(null, new object?[] { connection, reason })!;
    }

    private static void ReleaseExclusiveAccess(object lease)
    {
        var release = typeof(FastWriteback).GetMethod("ReleaseExclusiveAccess", BindingFlags.Static | BindingFlags.NonPublic)
                      ?? throw new InvalidOperationException("FastWriteback.ReleaseExclusiveAccess not found");
        release.Invoke(null, new object?[] { lease });
    }

    // ---------------------------------------------------------------------
    // CPU 设备项
    // ---------------------------------------------------------------------

    /// <summary>承载 PLC 软件容器的设备项（即 CPU）：遍历设备树，按软件名 / 设备项名确认。</summary>
    internal static object? FindCpuItem(ProjectService projects)
    {
        var plc = projects.PlcSoftware;
        var project = projects.Project;
        if (plc is null || project is null) return null;
        var plcName = Get(plc, "Name") as string ?? projects.PlcName ?? "";
        object? fallback = null;
        foreach (var device in Enumerate(Get(project, "Devices")))
        {
            foreach (var root in Enumerate(Get(device, "DeviceItems")))
            {
                var found = FindCpuIn(root, projects, plcName, ref fallback);
                if (found is not null) return found;
            }
        }
        return fallback;
    }

    private static object? FindCpuIn(object item, ProjectService projects, string plcName, ref object? fallback)
    {
        var container = projects.Connection.GetService(item, SoftwareContainerTypeName);
        var software = container is null ? null : Get(container, "Software");
        if (software is not null)
        {
            var itemName = Get(item, "Name") as string ?? "";
            var softwareName = Get(software, "Name") as string ?? "";
            if (plcName.Length > 0
                && (string.Equals(softwareName, plcName, StringComparison.OrdinalIgnoreCase)
                    || string.Equals(itemName, plcName, StringComparison.OrdinalIgnoreCase)))
            {
                return item;
            }
            fallback ??= item;
        }
        foreach (var child in Enumerate(Get(item, "DeviceItems")))
        {
            var found = FindCpuIn(child, projects, plcName, ref fallback);
            if (found is not null) return found;
        }
        return null;
    }

    // ---------------------------------------------------------------------
    // 连接配置（下载对话框的接口树）与可达设备
    // ---------------------------------------------------------------------

    public static OnlineConfigResult DescribeConfiguration(TiaConnection connection, ProjectService projects)
    {
        var result = new OnlineConfigResult();
        try
        {
            var configuration = GetConfiguration(connection, projects);
            if (configuration is null)
            {
                result.Ok = true;
                return result;
            }
            result.Ok = true;
            result.IsConfigured = Get(configuration, "IsConfigured") is true;
            foreach (var mode in Enumerate(Get(configuration, "Modes")))
            {
                var modeEntry = new OnlineConfigMode { Name = Get(mode, "Name") as string ?? "" };
                foreach (var pcInterface in Enumerate(Get(mode, "PcInterfaces")))
                {
                    var pcEntry = new OnlineConfigPcInterface
                    {
                        Name = Get(pcInterface, "Name") as string ?? "",
                        Number = Convert.ToInt32(Get(pcInterface, "Number") ?? 0),
                        Addresses = AddressList(Get(pcInterface, "Addresses")),
                    };
                    foreach (var targetInterface in Enumerate(Get(pcInterface, "TargetInterfaces")))
                    {
                        pcEntry.TargetInterfaces.Add(new OnlineConfigTargetInterface
                        {
                            Name = Get(targetInterface, "Name") as string ?? "",
                            Addresses = AddressList(Get(targetInterface, "Addresses")),
                        });
                    }
                    modeEntry.PcInterfaces.Add(pcEntry);
                }
                result.Modes.Add(modeEntry);
            }
        }
        catch (Exception ex)
        {
            result.Error = ToError(ex, "online_config_failed");
        }
        return result;
    }

    /// <summary>逐个 PC 接口执行 GetAccessibleDevices —— 与下载对话框的“开始搜索”等价。</summary>
    public static OnlineScanResult Scan(TiaConnection connection, ProjectService projects)
    {
        var result = new OnlineScanResult();
        try
        {
            var configuration = GetConfiguration(connection, projects);
            if (configuration is null)
            {
                result.Ok = true;
                return result;
            }
            result.Ok = true;
            foreach (var mode in Enumerate(Get(configuration, "Modes")))
            {
                foreach (var pcInterface in Enumerate(Get(mode, "PcInterfaces")))
                {
                    var entry = new OnlineScanInterface { Name = Get(pcInterface, "Name") as string ?? "" };
                    try
                    {
                        entry.Devices.AddRange(AccessibleDevices(pcInterface));
                    }
                    catch (Exception ex)
                    {
                        entry.Error = Unwrap(ex).Message;
                    }
                    result.Interfaces.Add(entry);
                }
            }
        }
        catch (Exception ex)
        {
            result.Error = ToError(ex, "online_scan_failed");
        }
        return result;
    }

    private static object? GetConfiguration(TiaConnection connection, ProjectService projects)
    {
        var cpuItem = FindCpuItem(projects) ?? throw new InvalidOperationException("PLC software container not found below the devices");
        var provider = connection.GetService(cpuItem, DownloadProviderTypeName)
                       ?? throw new InvalidOperationException("DownloadProvider is not offered by the CPU device item");
        return Get(provider, "Configuration");
    }

    private static List<OnlineScanDevice> AccessibleDevices(object pcInterface)
    {
        var method = pcInterface.GetType().GetMethod("GetAccessibleDevices", Type.EmptyTypes);
        return Enumerate(method?.Invoke(pcInterface, null))
            .Select(device => new OnlineScanDevice
            {
                Name = Get(device, "Name") as string ?? "",
                Address = Get(device, "Address") as string,
                DeviceSeries = Get(device, "DeviceSeries") as string,
                MacAddress = Get(device, "MACAddress") as string,
            })
            .ToList();
    }

    private static List<string> AddressList(object? composition) =>
        composition is null
            ? new List<string>()
            : Enumerate(composition).Select(address => $"{Get(address, "Name")}={Get(address, "Address")}").ToList();

    // ---------------------------------------------------------------------
    // CPU 地址
    // ---------------------------------------------------------------------

    /// <summary>PROFINET 接口节点的地址；第一个带 Address 属性的节点即 X1。</summary>
    public static CpuAddressResult GetCpuAddress(TiaConnection connection, ProjectService projects)
    {
        var result = new CpuAddressResult();
        try
        {
            var node = FindAddressNode(connection, projects)
                       ?? throw new InvalidOperationException("no PROFINET interface node with an Address attribute below the CPU");
            result.Ok = true;
            result.Ip = GetAttribute(node, "Address") as string;
            result.Mask = GetAttribute(node, "SubnetMask") as string;
        }
        catch (Exception ex)
        {
            result.Error = ToError(ex, "cpu_address_read_failed");
        }
        return result;
    }

    public static CpuAddressResult SetCpuAddress(TiaConnection connection, ProjectService projects, string ip, string? mask)
    {
        var result = new CpuAddressResult();
        try
        {
            if (string.IsNullOrWhiteSpace(ip)) throw new ArgumentException("ip required");
            var node = FindAddressNode(connection, projects)
                       ?? throw new InvalidOperationException("no PROFINET interface node with an Address attribute below the CPU");
            result.OriginalIp = GetAttribute(node, "Address") as string;
            result.OriginalMask = GetAttribute(node, "SubnetMask") as string;

            var (lease, skipReason) = AcquireExclusiveAccess(connection, "PLC_Chat 正在设置 CPU 地址...");
            result.ExclusiveAccessSkipReason = skipReason;
            try
            {
                SetAttribute(node, "Address", ip.Trim());
                if (!string.IsNullOrWhiteSpace(mask) && AttributeNames(node).Contains("SubnetMask"))
                    SetAttribute(node, "SubnetMask", mask!.Trim());
            }
            finally
            {
                if (lease is not null) ReleaseExclusiveAccess(lease);
            }

            result.Ok = true;
            result.Ip = GetAttribute(node, "Address") as string;
            result.Mask = GetAttribute(node, "SubnetMask") as string;
        }
        catch (Exception ex)
        {
            result.Error = ToError(ex, "cpu_address_set_failed");
        }
        return result;
    }

    /// <summary>网络接口特性挂在 CPU 项的 PROFINET 接口子项上（深度随 CPU 类型而异，故递归）。</summary>
    private static object? FindAddressNode(TiaConnection connection, ProjectService projects)
    {
        var cpuItem = FindCpuItem(projects);
        if (cpuItem is null) return null;
        return Walk(cpuItem)
            .Select(item => connection.GetService(item, NetworkInterfaceTypeName))
            .Where(feature => feature is not null)
            .SelectMany(feature => Enumerate(Get(feature, "Nodes")))
            .FirstOrDefault(node => AttributeNames(node).Contains("Address"));
    }

    private static IEnumerable<object> Walk(object item)
    {
        yield return item;
        foreach (var child in Enumerate(Get(item, "DeviceItems")))
        {
            foreach (var nested in Walk(child)) yield return nested;
        }
    }

    // ---------------------------------------------------------------------
    // OPC UA 服务器
    // ---------------------------------------------------------------------

    /// <summary>打开/关闭 CPU 的 OPC UA 服务器；打开时把已购许可对齐到所需许可。</summary>
    public static OpcUaServerResult SetOpcUaServer(TiaConnection connection, ProjectService projects, bool enable)
    {
        var result = new OpcUaServerResult();
        try
        {
            var cpuItem = FindCpuItem(projects) ?? throw new InvalidOperationException("PLC software container not found below the devices");
            var serverItem = Walk(cpuItem).FirstOrDefault(item => AttributeNames(item).Contains("OpcUaServer"))
                            ?? throw new InvalidOperationException("no device item with an OpcUaServer attribute below the CPU");

            var (lease, skipReason) = AcquireExclusiveAccess(connection, "PLC_Chat 正在设置 OPC UA 服务器...");
            result.ExclusiveAccessSkipReason = skipReason;
            try
            {
                SetAttribute(serverItem, "OpcUaServer", enable);
                if (enable && AttributeNames(cpuItem).Contains("OpcUaPurchasedLicense"))
                {
                    var required = GetAttribute(cpuItem, "OpcUaRequiredLicense");
                    if (required is not null) SetAttribute(cpuItem, "OpcUaPurchasedLicense", required);
                }
                if (enable)
                {
                    // Best-effort 兼容无证书/匿名只读监控（不同 TIA V19 固件属性名可能不同，存在才写，失败记 notes）
                    var attrNames = AttributeNames(serverItem);
                    foreach (var attr in new[] { "OpcUaSecurityNoSecurity", "OpcUaAllowNoSecurity", "OpcUaAnonymousAuthentication", "OpcUaGuestAuthentication" })
                    {
                        if (!attrNames.Contains(attr)) continue;
                        try
                        {
                            if (GetAttribute(serverItem, attr) is false)
                            {
                                SetAttribute(serverItem, attr, true);
                                result.Notes.Add($"enabled {attr} for read-only monitor");
                            }
                        }
                        catch (Exception inner)
                        {
                            result.Notes.Add($"{attr} skipped: {Unwrap(inner).Message}");
                        }
                    }
                }
            }
            finally
            {
                if (lease is not null) ReleaseExclusiveAccess(lease);
            }

            result.Ok = true;
            result.Enabled = GetAttribute(serverItem, "OpcUaServer") is true;
            result.Port = ToLongOrNull(GetAttribute(serverItem, "OpcUaPort")) ?? 4840;
            result.PurchasedLicense = ToLongOrNull(GetAttribute(cpuItem, "OpcUaPurchasedLicense"));
            result.RequiredLicense = ToLongOrNull(GetAttribute(cpuItem, "OpcUaRequiredLicense"));
            result.ApplicationName = GetAttribute(serverItem, "OpcUaApplicationName") as string;
        }
        catch (Exception ex)
        {
            result.Error = ToError(ex, "opc_ua_set_failed");
        }
        return result;
    }

    // ---------------------------------------------------------------------
    // 硬件编译
    // ---------------------------------------------------------------------

    /// <summary>CPU 设备项的 ICompilable.Compile()：改了地址或 OPC UA 之后必须重新编译硬件。</summary>
    public static CompilePlcResult CompileHardware(TiaConnection connection, ProjectService projects)
    {
        var result = new CompilePlcResult();
        try
        {
            var cpuItem = FindCpuItem(projects) ?? throw new InvalidOperationException("PLC software container not found below the devices");
            var compilable = connection.GetService(cpuItem, ICompilableTypeName)
                             ?? throw new InvalidOperationException("ICompilable is not offered by the CPU device item");
            var compile = connection.EngineeringAssembly?.GetType(ICompilableTypeName)?.GetMethod("Compile")
                          ?? compilable.GetType().GetMethod("Compile", Type.EmptyTypes)
                          ?? throw new MissingMethodException(ICompilableTypeName, "Compile");
            var outcome = compile.Invoke(compilable, null);
            result.ApiAvailable = true;
            result.State = Get(outcome, "State")?.ToString();
            result.ErrorCount = Convert.ToInt32(Get(outcome, "ErrorCount") ?? 0);
            result.WarningCount = Convert.ToInt32(Get(outcome, "WarningCount") ?? 0);
            result.Messages = new List<CompileMessageItem>();
            CollectCompilerMessages(Get(outcome, "Messages"), "", result.Messages);
            result.Ok = result.ErrorCount == 0;
            if (!result.Ok)
                result.Error = new ToolError { Code = "hardware_compile_failed", Message = $"hardware compile reported {result.ErrorCount} error(s)" };
        }
        catch (Exception ex)
        {
            result.Error = ToError(ex, "hardware_compile_failed");
        }
        return result;
    }

    private static void CollectCompilerMessages(object? messages, string path, List<CompileMessageItem> sink)
    {
        foreach (var message in Enumerate(messages))
        {
            var here = JoinPath(path, Get(message, "Path") as string);
            // 编译结果里只有路径没有说明的节点仅用于分组，不下发。
            var description = Get(message, "Description") as string;
            if (!string.IsNullOrWhiteSpace(description))
            {
                sink.Add(new CompileMessageItem
                {
                    State = Get(message, "State")?.ToString() ?? "",
                    Path = here,
                    Description = description!.Trim(),
                });
            }
            CollectCompilerMessages(Get(message, "Messages"), here, sink);
        }
    }

    private static string JoinPath(string parent, string? child)
    {
        if (string.IsNullOrEmpty(child)) return parent;
        return parent.Length == 0 ? child! : parent + " / " + child;
    }

    // ---------------------------------------------------------------------
    // 下载
    // ---------------------------------------------------------------------

    public static DownloadResult Download(TiaConnection connection, ProjectService projects, DownloadRequest request)
    {
        var clock = Stopwatch.StartNew();
        var result = new DownloadResult { Target = request.Target };
        try
        {
            if (!request.Confirm)
                throw new InvalidOperationException("download is a human-triggered action: send confirm=true from an explicit user action");

            var cpuItem = FindCpuItem(projects) ?? throw new InvalidOperationException("PLC software container not found below the devices");
            result.CpuItem = Get(cpuItem, "Name") as string;
            var provider = connection.GetService(cpuItem, DownloadProviderTypeName)
                           ?? throw new InvalidOperationException("DownloadProvider is not offered by the CPU device item");
            var configuration = Get(provider, "Configuration")
                                ?? throw new InvalidOperationException("DownloadProvider has no connection configuration");

            var target = ResolveTarget(configuration, request, result.Notes)
                         ?? throw new InvalidOperationException(NoTargetMessage(request));
            result.PcInterface = Get(target.Pc, "Name") as string;
            result.TargetInterface = Get(target.Target, "Name") as string;
            // 先搜索：失败时能区分“接口上没有这台 PLC”和“找到了但连不上”。
            try { result.Devices.AddRange(AccessibleDevices(target.Pc)); }
            catch (Exception ex) { result.Notes.Add("search on " + result.PcInterface + " failed: " + Unwrap(ex).Message); }

            // 第二个重载：接口下指定一个地址（没有就新建）。
            object? address = null;
            if (!string.IsNullOrWhiteSpace(request.TargetAddress))
            {
                var addresses = Get(target.Target, "Addresses");
                address = Enumerate(addresses)
                    .FirstOrDefault(candidate => string.Equals(Get(candidate, "Address") as string, request.TargetAddress, StringComparison.OrdinalIgnoreCase));
                if (address is null)
                {
                    var create = addresses?.GetType().GetMethod("Create", new[] { typeof(string) })
                                 ?? throw new InvalidOperationException("the target interface does not allow creating an address");
                    address = create.Invoke(addresses, new object?[] { request.TargetAddress });
                    result.Notes.Add($"created target address {request.TargetAddress} below {result.TargetInterface}");
                }
            }

            result.CpuAddressBefore = GetCpuAddress(connection, projects).Ip;

            var engineering = connection.EngineeringAssembly ?? throw new InvalidOperationException("Siemens.Engineering not loaded");
            var delegateType = engineering.GetType("Siemens.Engineering.Download.DownloadConfigurationDelegate", throwOnError: true)!;
            var configurationType = delegateType.GetMethod("Invoke")!.GetParameters()[0].ParameterType;
            var answer = CreateAnswerDelegate(delegateType, configurationType, new DownloadAnswers(request, result.Messages));
            var options = Enum.Parse(engineering.GetType(DownloadOptionsTypeName, throwOnError: true)!, request.Options, ignoreCase: true);

            // 只认第一个参数是 IConfiguration 的重载；按是否有地址决定 4 参或 5 参。
            var download = provider.GetType().GetMethods(BindingFlags.Instance | BindingFlags.Public)
                .Where(m => m.Name == "Download" && m.GetParameters()[0].ParameterType.Name == "IConfiguration")
                .First(m => m.GetParameters().Length == (address is null ? 4 : 5));
            var args = address is null
                ? new object?[] { target.Target, answer, answer, options }
                : new object?[] { target.Target, address, answer, answer, options };
            var outcome = download.Invoke(provider, args);

            result.State = Get(outcome, "State")?.ToString();
            result.Errors = Convert.ToInt32(Get(outcome, "ErrorCount") ?? 0);
            result.Warnings = Convert.ToInt32(Get(outcome, "WarningCount") ?? 0);
            // 保留预下载问答记录（DownloadAnswers），把 Portal 下载结果消息追加在后
            foreach (var message in Enumerate(Get(outcome, "Messages"))) CollectDownloadMessages(message, "", result);
            result.Ok = result.Errors == 0 && !string.Equals(result.State, "Error", StringComparison.OrdinalIgnoreCase);
            if (!result.Ok)
                result.Error = new ToolError { Code = "download_reported_errors", Message = $"download state {result.State}, {result.Errors} error(s)" };
        }
        catch (Exception ex)
        {
            result.Ok = false;
            result.Error = ToError(ex, "download_failed");
            result.Error.Message = DescribeDownloadException(Unwrap(ex));
        }
        result.ElapsedSeconds = Math.Round(clock.Elapsed.TotalSeconds, 1);
        return result;
    }

    private static void CollectDownloadMessages(object message, string indent, DownloadResult result)
    {
        var text = Get(message, "Message") as string ?? "";
        result.Messages.Add(new DownloadMessage { State = Get(message, "State")?.ToString() ?? "", Text = indent + text });
        foreach (var child in Enumerate(Get(message, "Messages")))
            CollectDownloadMessages(child, indent + "  ", result);
    }

    private static (object Pc, object Target)? ResolveTarget(object configuration, DownloadRequest request, List<string> notes)
    {
        var pcFilter = request.PcInterface ?? "";
        var targetFilter = string.IsNullOrWhiteSpace(request.TargetInterface) ? "1 X1" : request.TargetInterface!;
        var wantPlcSim = string.Equals(request.Target, "plcsim", StringComparison.OrdinalIgnoreCase);
        (object Pc, object Target)? fallback = null;
        var candidates = new List<string>();
        foreach (var mode in Enumerate(Get(configuration, "Modes")))
        {
            foreach (var pcInterface in Enumerate(Get(mode, "PcInterfaces")))
            {
                var pcName = Get(pcInterface, "Name") as string ?? "";
                if (pcFilter.Length > 0 && pcName.IndexOf(pcFilter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                if (pcFilter.Length == 0 && wantPlcSim && pcName.IndexOf("PLCSIM", StringComparison.OrdinalIgnoreCase) < 0) continue;
                foreach (var targetInterface in Enumerate(Get(pcInterface, "TargetInterfaces")))
                {
                    var targetName = Get(targetInterface, "Name") as string ?? "";
                    candidates.Add(pcName + " / " + targetName);
                    if (targetName.IndexOf(targetFilter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    return (pcInterface, targetInterface);
                }
                // 没有名为 "1 X1" 的目标接口时退回该 PC 接口的第一个目标接口。
                var any = Enumerate(Get(pcInterface, "TargetInterfaces")).FirstOrDefault();
                if (any is not null && fallback is null) fallback = (pcInterface, any);
            }
        }
        if (candidates.Count > 0) notes.Add("target interfaces considered: " + string.Join("; ", candidates));
        return fallback;
    }

    private static string NoTargetMessage(DownloadRequest request) =>
        request.Target == "plcsim"
            ? "no PLCSIM PC interface offered by the Portal (start a simulator instance first, or set pcInterface); see /online/config"
            : "no PC / target interface matches; see /online/config and set pcInterface / targetInterface";

    /// <summary>
    /// 生成 DownloadConfigurationDelegate（Openness 的委托类型编译期不可见，用表达式树按运行时类型构造）。
    /// 回调把用户预先给定的答案写进 CurrentSelection，并把 Portal 的问题原文记进日志。
    /// </summary>
    private static Delegate CreateAnswerDelegate(Type delegateType, Type configurationType, DownloadAnswers answers)
    {
        var handler = typeof(OnlineService).GetMethod(nameof(ApplyAnswer), BindingFlags.Static | BindingFlags.NonPublic)!;
        var parameter = Expression.Parameter(configurationType, "configuration");
        var body = Expression.Call(handler, parameter, Expression.Constant(answers));
        return Expression.Lambda(delegateType, body, parameter).Compile();
    }

    private static void ApplyAnswer(object configuration, DownloadAnswers answers)
    {
        var name = configuration.GetType().Name;
        string? selection = null;
        if (FixedSelections.TryGetValue(name, out var fixedSelection))
        {
            if (IsAllowed(answers.Request, name)) selection = fixedSelection;
        }
        else if (name == "TargetForSoftware" && !string.IsNullOrWhiteSpace(answers.Request.TargetForSoftware))
        {
            selection = answers.Request.TargetForSoftware;
        }
        var message = Get(configuration, "Message") as string ?? "";
        if (selection is null)
        {
            answers.Log.Add(new DownloadMessage { State = "Question", Text = $"[{name}] {message} -> default" });
            return;
        }
        var assembly = configuration.GetType().Assembly;
        Type? selectionsType = assembly.GetType(configuration.GetType().Namespace + "." + name + "Selections");
        if (selectionsType is null)
        {
            Type[] allTypes;
            try
            {
                allTypes = assembly.GetTypes();
            }
            catch (ReflectionTypeLoadException ex)
            {
                allTypes = ex.Types.Where(t => t is not null).ToArray()!;
            }
            selectionsType = allTypes.FirstOrDefault(type => type.Name == name + "Selections");
        }
        if (selectionsType is null)
            throw new InvalidOperationException($"no selections enum for {name}");
        var property = configuration.GetType().GetProperty("CurrentSelection")
                       ?? throw new InvalidOperationException($"{name} has no CurrentSelection");
        property.SetValue(configuration, Enum.Parse(selectionsType, selection!, ignoreCase: true));
        answers.Log.Add(new DownloadMessage { State = "Question", Text = $"[{name}] {message} -> {selection}" });
    }

    private static bool IsAllowed(DownloadRequest request, string configurationName) => configurationName switch
    {
        "StopModules" or "StopHSystemOrModule" => request.StopModules,
        "StartModules" or "StartBackupModules" => request.StartModules,
        "DifferentTargetConfiguration" => request.AcceptDifferentTarget,
        "OverwriteSystemData" => request.OverwriteSystemData,
        _ => false,
    };

    /// <summary>TargetForSoftware 未指定时按目标推断：仿真用 PLCSIM Advanced 编译目标，真机用 CPU。</summary>
    internal static string DefaultTargetForSoftware(string target) =>
        string.Equals(target, "plcsim", StringComparison.OrdinalIgnoreCase) ? "PlcSimulationAdvanced" : "Cpu";

    private static string DescribeDownloadException(Exception exception)
    {
        var parts = new List<string>();
        for (var current = exception; current is not null; current = current.InnerException)
        {
            var message = current.Message?.Trim() ?? "";
            if (message.Length > 0 && !parts.Contains(message)) parts.Add(message);
        }
        return string.Join(" | ", parts);
    }

    // ---------------------------------------------------------------------
    // 反射小工具
    // ---------------------------------------------------------------------

    private static IEnumerable<object> Enumerate(object? source)
    {
        if (source is not IEnumerable enumerable) yield break;
        foreach (var item in enumerable)
        {
            if (item is not null) yield return item;
        }
    }

    private static object? Get(object? obj, string name)
    {
        if (obj is null) return null;
        var flags = BindingFlags.Public | BindingFlags.Instance;
        return obj.GetType().GetProperty(name, flags)?.GetValue(obj)
               ?? obj.GetType().GetField(name, flags)?.GetValue(obj);
    }

    private static HashSet<string> AttributeNames(object engineeringObject)
    {
        var names = new HashSet<string>(StringComparer.Ordinal);
        var method = engineeringObject.GetType().GetMethod("GetAttributeInfos", Type.EmptyTypes);
        foreach (var info in Enumerate(method?.Invoke(engineeringObject, null)))
        {
            var name = Get(info, "Name") as string;
            if (name is not null) names.Add(name);
        }
        return names;
    }

    private static object? GetAttribute(object engineeringObject, string name)
    {
        var method = engineeringObject.GetType().GetMethod("GetAttribute", new[] { typeof(string) });
        return method?.Invoke(engineeringObject, new object?[] { name });
    }

    private static void SetAttribute(object engineeringObject, string name, object value)
    {
        var method = engineeringObject.GetType().GetMethod("SetAttribute", new[] { typeof(string), typeof(object) })
                     ?? throw new MissingMethodException(engineeringObject.GetType().FullName, "SetAttribute(string, object)");
        method.Invoke(engineeringObject, new[] { name, value });
    }

    private static long? ToLongOrNull(object? value) => value is null ? null : Convert.ToInt64(value);

    private static Exception Unwrap(Exception exception)
    {
        var current = exception;
        while (current is TargetInvocationException { InnerException: not null })
            current = current.InnerException;
        return current;
    }

    private static ToolError ToError(Exception exception, string code)
    {
        var baseException = Unwrap(exception);
        var inner = new List<string>();
        for (var current = baseException.InnerException; current is not null; current = current.InnerException)
            inner.Add(current.Message);
        return new ToolError { Code = code, Message = baseException.Message, InnerMessages = inner.Count == 0 ? null : inner };
    }

    private sealed class DownloadAnswers
    {
        public DownloadAnswers(DownloadRequest request, List<DownloadMessage> log)
        {
            Request = request;
            Log = log;
        }

        public DownloadRequest Request { get; }
        public List<DownloadMessage> Log { get; }
    }
}

// -------------------------------------------------------------------------
// 供 gateway / 诊断使用的数据结构（camelCase JSON）
// -------------------------------------------------------------------------

public sealed class OnlineConfigResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("isConfigured")]
    public bool IsConfigured { get; set; }

    [JsonPropertyName("modes")]
    public List<OnlineConfigMode> Modes { get; set; } = new();

    [JsonPropertyName("error")]
    public ToolError? Error { get; set; }
}

public sealed class OnlineConfigMode
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("pcInterfaces")]
    public List<OnlineConfigPcInterface> PcInterfaces { get; set; } = new();
}

public sealed class OnlineConfigPcInterface
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("number")]
    public int Number { get; set; }

    [JsonPropertyName("addresses")]
    public List<string> Addresses { get; set; } = new();

    [JsonPropertyName("targetInterfaces")]
    public List<OnlineConfigTargetInterface> TargetInterfaces { get; set; } = new();
}

public sealed class OnlineConfigTargetInterface
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("addresses")]
    public List<string> Addresses { get; set; } = new();
}

public sealed class OnlineScanResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("interfaces")]
    public List<OnlineScanInterface> Interfaces { get; set; } = new();

    [JsonPropertyName("error")]
    public ToolError? Error { get; set; }
}

public sealed class OnlineScanInterface
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("devices")]
    public List<OnlineScanDevice> Devices { get; set; } = new();

    [JsonPropertyName("error")]
    public string? Error { get; set; }
}

public sealed class OnlineScanDevice
{
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("address")]
    public string? Address { get; set; }

    [JsonPropertyName("deviceSeries")]
    public string? DeviceSeries { get; set; }

    [JsonPropertyName("macAddress")]
    public string? MacAddress { get; set; }
}

public sealed class CpuAddressResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("ip")]
    public string? Ip { get; set; }

    [JsonPropertyName("mask")]
    public string? Mask { get; set; }

    [JsonPropertyName("originalIp")]
    public string? OriginalIp { get; set; }

    [JsonPropertyName("originalMask")]
    public string? OriginalMask { get; set; }

    [JsonPropertyName("exclusiveAccessSkipReason")]
    public string? ExclusiveAccessSkipReason { get; set; }

    [JsonPropertyName("notes")]
    public List<string> Notes { get; set; } = new();

    [JsonPropertyName("error")]
    public ToolError? Error { get; set; }
}

public sealed class OpcUaServerResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    [JsonPropertyName("enabled")]
    public bool Enabled { get; set; }

    [JsonPropertyName("port")]
    public long Port { get; set; } = 4840;

    [JsonPropertyName("applicationName")]
    public string? ApplicationName { get; set; }

    [JsonPropertyName("purchasedLicense")]
    public long? PurchasedLicense { get; set; }

    [JsonPropertyName("requiredLicense")]
    public long? RequiredLicense { get; set; }

    [JsonPropertyName("exclusiveAccessSkipReason")]
    public string? ExclusiveAccessSkipReason { get; set; }

    [JsonPropertyName("notes")]
    public List<string> Notes { get; set; } = new();

    [JsonPropertyName("error")]
    public ToolError? Error { get; set; }
}

public sealed class DownloadMessage
{
    [JsonPropertyName("state")]
    public string State { get; set; } = "";

    [JsonPropertyName("text")]
    public string Text { get; set; } = "";
}

public sealed class DownloadResult
{
    [JsonPropertyName("ok")]
    public bool Ok { get; set; }

    /// <summary>Portal 报告的下载状态：Success / Warning / Error。</summary>
    [JsonPropertyName("state")]
    public string? State { get; set; }

    [JsonPropertyName("errors")]
    public int Errors { get; set; }

    [JsonPropertyName("warnings")]
    public int Warnings { get; set; }

    /// <summary>下载前问答与 Portal 的逐条结果。</summary>
    [JsonPropertyName("messages")]
    public List<DownloadMessage> Messages { get; set; } = new();

    [JsonPropertyName("notes")]
    public List<string> Notes { get; set; } = new();

    [JsonPropertyName("target")]
    public string Target { get; set; } = "";

    [JsonPropertyName("pcInterface")]
    public string? PcInterface { get; set; }

    [JsonPropertyName("targetInterface")]
    public string? TargetInterface { get; set; }

    /// <summary>下载前在选择到的 PC 接口上搜索到的设备，用于区分“没找到 PLC”和“找到了连不上”。</summary>
    [JsonPropertyName("devices")]
    public List<OnlineScanDevice> Devices { get; set; } = new();

    [JsonPropertyName("cpuItem")]
    public string? CpuItem { get; set; }

    [JsonPropertyName("cpuAddressBefore")]
    public string? CpuAddressBefore { get; set; }

    [JsonPropertyName("elapsedSeconds")]
    public double ElapsedSeconds { get; set; }

    [JsonPropertyName("error")]
    public ToolError? Error { get; set; }
}

public sealed class DownloadRequest
{
    /// <summary>plcsim = 自动选 PLCSIM 接口；device = 按 pcInterface 指定。</summary>
    [JsonPropertyName("target")]
    public string Target { get; set; } = "plcsim";

    [JsonPropertyName("confirm")]
    public bool Confirm { get; set; }

    [JsonPropertyName("pcInterface")]
    public string? PcInterface { get; set; }

    [JsonPropertyName("targetInterface")]
    public string? TargetInterface { get; set; }

    /// <summary>给定后走第二个重载：接口下指定（必要时新建）一个地址交给 Portal。</summary>
    [JsonPropertyName("targetAddress")]
    public string? TargetAddress { get; set; }

    [JsonPropertyName("options")]
    public string Options { get; set; } = "Hardware, Software";

    [JsonPropertyName("stopModules")]
    public bool StopModules { get; set; } = true;

    [JsonPropertyName("startModules")]
    public bool StartModules { get; set; } = true;

    [JsonPropertyName("acceptDifferentTarget")]
    public bool AcceptDifferentTarget { get; set; } = true;

    [JsonPropertyName("overwriteSystemData")]
    public bool OverwriteSystemData { get; set; } = true;

    /// <summary>PlcSimulationAdvanced / Cpu；空则按 target 推断。</summary>
    [JsonPropertyName("targetForSoftware")]
    public string? TargetForSoftware { get; set; }

    public static DownloadRequest FromJson(JsonElement root)
    {
        var request = new DownloadRequest();
        if (root.ValueKind != JsonValueKind.Object) return request;
        request.Target = GetString(root, "target") ?? request.Target;
        request.Confirm = GetBool(root, "confirm") ?? false;
        request.PcInterface = GetString(root, "pcInterface");
        request.TargetInterface = GetString(root, "targetInterface");
        request.TargetAddress = GetString(root, "targetAddress");
        request.Options = GetString(root, "options") ?? request.Options;
        request.StopModules = GetBool(root, "stopModules") ?? request.StopModules;
        request.StartModules = GetBool(root, "startModules") ?? request.StartModules;
        request.AcceptDifferentTarget = GetBool(root, "acceptDifferentTarget") ?? request.AcceptDifferentTarget;
        request.OverwriteSystemData = GetBool(root, "overwriteSystemData") ?? request.OverwriteSystemData;
        request.TargetForSoftware = GetString(root, "targetForSoftware") ?? OnlineService.DefaultTargetForSoftware(request.Target);
        return request;
    }

    private static string? GetString(JsonElement root, string name) =>
        root.TryGetProperty(name, out var el) && el.ValueKind == JsonValueKind.String ? el.GetString() : null;

    private static bool? GetBool(JsonElement root, string name) =>
        root.TryGetProperty(name, out var el) && el.ValueKind is JsonValueKind.True or JsonValueKind.False ? el.GetBoolean() : null;
}
