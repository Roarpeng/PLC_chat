using System.Collections.Concurrent;
using System.Net;
using System.Text;
using System.Text.Json;
using System.Threading;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>
/// Resident Openness session: single STA worker thread, HTTP on 127.0.0.1.
/// Keeps one project open across write/compile rounds.
/// Also owns the PLCSIM Advanced instance used for debugging: an instance registered through the
/// simulator API disappears with the process that registered it, so it has to live in this process.
/// </summary>
public sealed class SessionServer : IDisposable
{
    private readonly HttpListener _listener = new();
    private readonly string? _token;
    private readonly ConcurrentQueue<Action> _queue = new();
    private readonly AutoResetEvent _signal = new(false);
    private readonly Thread _sta;
    private volatile bool _running = true;

    private TiaConnection? _connection;
    private ProjectService? _projects;
    private BlockService? _blocks;
    private string? _openProjectPath;
    private PlcSimRuntime? _plcSim;
    private volatile string? _heldInstanceName;
    private string? _plcSimError;
    private bool _hardwareDirty;

    public SessionServer(string host, int port, string? token)
    {
        _token = string.IsNullOrWhiteSpace(token) ? null : token.Trim();
        var prefix = $"http://{host}:{port}/";
        _listener.Prefixes.Add(prefix);
        _sta = new Thread(StaLoop)
        {
            IsBackground = true,
            Name = "TiaOpenness.STA",
        };
        try
        {
            _sta.SetApartmentState(ApartmentState.STA);
        }
        catch
        {
            // already started / not supported — continue
        }
    }

    public void Run()
    {
        _sta.Start();
        _listener.Start();
        Console.Error.WriteLine($"TiaOpenness serve listening on {string.Join(",", _listener.Prefixes)}");
        while (_running)
        {
            HttpListenerContext ctx;
            try
            {
                ctx = _listener.GetContext();
            }
            catch (HttpListenerException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }

            ThreadPool.QueueUserWorkItem(_ => Handle(ctx));
        }
    }

    private void StaLoop()
    {
        while (_running)
        {
            _signal.WaitOne(500);
            while (_queue.TryDequeue(out var work))
            {
                try
                {
                    work();
                }
                catch
                {
                    // swallow — callers get error via callback
                }
            }
        }
    }

    private void RunOnSta(Action action)
    {
        using var done = new ManualResetEventSlim(false);
        Exception? caught = null;
        _queue.Enqueue(() =>
        {
            try
            {
                action();
            }
            catch (Exception ex)
            {
                caught = ex;
            }
            finally
            {
                done.Set();
            }
        });
        _signal.Set();
        done.Wait();
        if (caught is not null) throw caught;
    }

    private T RunOnSta<T>(Func<T> func)
    {
        T? result = default;
        RunOnSta(() => { result = func(); });
        return result!;
    }

    private void Handle(HttpListenerContext ctx)
    {
        try
        {
            if (_token is not null)
            {
                var auth = ctx.Request.Headers["Authorization"] ?? "";
                if (!auth.Equals($"Bearer {_token}", StringComparison.Ordinal))
                {
                    WriteJson(ctx, 401, new { ok = false, error = "unauthorized" });
                    return;
                }
            }

            var path = (ctx.Request.Url?.AbsolutePath ?? "/").TrimEnd('/').ToLowerInvariant();
            if (path.Length == 0) path = "/";

            if (ctx.Request.HttpMethod == "GET" && path is "/health" or "/")
            {
                WriteJson(ctx, 200, new
                {
                    ok = true,
                    status = "ok",
                    openProject = _openProjectPath,
                    plcSimInstance = _heldInstanceName,
                    hardwareDirty = _hardwareDirty,
                });
                return;
            }

            var body = ReadBody(ctx.Request);
            using var doc = string.IsNullOrWhiteSpace(body)
                ? JsonDocument.Parse("{}")
                : JsonDocument.Parse(body);
            var root = doc.RootElement;

            object payload = path switch
            {
                "/open" => RunOnSta(() => Open(root)),
                "/compile-plc" => RunOnSta(() => CompilePlc(root)),
                "/compile-hmi" => RunOnSta(() => CompileHmi(root)),
                "/save" => RunOnSta(() => Save(root)),
                "/close" => RunOnSta(() => Close()),
                "/generate-from-source" => RunOnSta(() => GenerateFromSource(root)),
                "/import-xml" => RunOnSta(() => ImportXml(root)),
                "/hmi-unified-apply" => RunOnSta(() => HmiUnifiedApply(root)),
                "/fast-writeback" => RunOnSta(() => FastWritebackRoute(root)),
                // 调试闭环：仿真实例、下载、OPC UA 开关（下载必须带 confirm=true，由人触发）
                "/plcsim/status" => RunOnSta(() => PlcSimStatusRoute()),
                "/plcsim/start" => RunOnSta(() => PlcSimStartRoute(root)),
                "/plcsim/operate" => RunOnSta(() => PlcSimOperateRoute(root)),
                "/plcsim/read" => RunOnSta(() => PlcSimReadRoute(root)),
                "/online/config" => RunOnSta(() => OnlineConfigRoute(root)),
                "/online/scan" => RunOnSta(() => OnlineScanRoute(root)),
                "/online/cpu-address" => RunOnSta(() => SetCpuAddressRoute(root)),
                "/online/opc-ua" => RunOnSta(() => OpcUaRoute(root)),
                "/online/download" => RunOnSta(() => DownloadRoute(root)),
                _ => new { ok = false, error = $"unknown path {path}" },
            };
            WriteJson(ctx, 200, payload);
        }
        catch (Exception ex)
        {
            // Handle 跑在线程池线程上：任何逃逸的异常都会终止整个进程（连同它持有的仿真实例）。
            // 序列化本身失败时也必须吞掉，只记日志并关连接。
            try
            {
                WriteJson(ctx, 500, new { ok = false, error = ex.Message });
            }
            catch (Exception inner)
            {
                Console.Error.WriteLine("TiaOpenness response failed: " + OpennessMutate.Unwrap(inner).Message);
                try { ctx.Response.Close(); } catch { /* connection already gone */ }
            }
        }
    }

    private void EnsureCore()
    {
        if (_connection is not null) return;
        var version = Environment.GetEnvironmentVariable("TIA_VERSION") ?? TiaConnection.DefaultVersion;
        _connection = new TiaConnection(version);
        _projects = new ProjectService(_connection);
        _blocks = new BlockService(_projects);
    }

    private object Open(JsonElement root)
    {
        EnsureCore();
        var project = GetString(root, "project");
        if (string.IsNullOrWhiteSpace(project))
            return new { ok = false, error = "project required" };
        var plc = GetString(root, "plc");
        if (string.Equals(_openProjectPath, project, StringComparison.OrdinalIgnoreCase)
            && _projects?.Project is not null)
        {
            return new { ok = true, reused = true, project };
        }
        if (_projects?.Project is not null)
        {
            try { _projects.CloseProject(); } catch { /* ignore */ }
            _openProjectPath = null;
        }
        _hardwareDirty = false;
        var opened = _projects!.OpenProject(project, plc, withoutUi: true);
        if (opened.Ok) _openProjectPath = project;
        return new { ok = opened.Ok, project = opened, path = project };
    }

    private object CompilePlc(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var blocks = GetString(root, "blocks");
        if (!string.IsNullOrWhiteSpace(blocks))
        {
            var results = _blocks!.CompileBlocksStrict(blocks);
            var ok = results.All(r => r.Ok);
            return new { ok = ok, scope = "incremental_blocks", results = results };
        }
        var compiled = _blocks!.CompilePlcSoftwareStrict();
        return new { ok = compiled.Ok, scope = "full_software", compile = compiled };
    }

    private object CompileHmi(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var hmiName = GetString(root, "hmi");
        return HmiCompile.Compile(_projects!, hmiName);
    }

    private object Save(JsonElement _)
    {
        EnsureCore();
        if (_projects?.Project is null)
            return new { ok = false, error = "no project open" };
        try
        {
            var proj = _projects.Project!;
            var save = proj.GetType().GetMethod("Save", Type.EmptyTypes);
            save?.Invoke(proj, null);
            return new { ok = true };
        }
        catch (Exception ex)
        {
            return new { ok = false, error = ex.Message };
        }
    }

    private object Close()
    {
        try
        {
            _projects?.CloseProject();
        }
        catch { /* ignore */ }
        _openProjectPath = null;
        _hardwareDirty = false;
        return new { ok = true };
    }

    private object GenerateFromSource(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var scl = GetString(root, "scl");
        var unit = GetString(root, "unit") ?? GetString(root, "software_unit");
        if (string.IsNullOrWhiteSpace(scl) || !File.Exists(scl))
            return new { ok = false, error = "scl file required" };
        var generated = _blocks!.GenerateBlocksFromSource(scl, overwrite: true, softwareUnit: unit);
        return new { ok = generated.Ok, generate = generated };
    }

    private object ImportXml(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var xml = GetString(root, "xml");
        var kind = GetString(root, "kind") ?? "auto";
        var unit = GetString(root, "unit") ?? GetString(root, "software_unit");
        if (string.IsNullOrWhiteSpace(xml) || !File.Exists(xml))
            return new { ok = false, error = "xml file required" };
        var imported = _blocks!.ImportXml(xml, overwrite: true, kindHint: kind, softwareUnit: unit);
        return new { ok = imported.Ok, import = imported };
    }

    private object HmiUnifiedApply(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var opsPath = GetString(root, "ops");
        var hmiName = GetString(root, "hmi");
        if (string.IsNullOrWhiteSpace(opsPath) || !File.Exists(opsPath))
            return new { ok = false, error = "ops file required" };
        return HmiUnifiedApplyOps.Apply(_projects!, hmiName, opsPath);
    }

    private object FastWritebackRoute(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var request = FastWritebackRequest.FromJson(root);
        return FastWriteback.Execute(_connection!, _projects!, _blocks!, request);
    }

    // ---------------------------------------------------------------------
    // PLCSIM Advanced 实例（由本进程持有）
    // ---------------------------------------------------------------------

    private PlcSimRuntime? EnsurePlcSim()
    {
        if (_plcSim is not null) return _plcSim;
        _plcSim = PlcSimRuntime.TryCreate(out var error);
        _plcSimError = _plcSim is null ? error : null;
        return _plcSim;
    }

    private object PlcSimStatusRoute()
    {
        var runtime = EnsurePlcSim();
        if (runtime is null) return new { ok = false, error = _plcSimError };
        var status = runtime.Describe();
        status.DefaultAdapter = PlcSimRuntime.PickDefaultAdapter(status.NetInterfaces)?.Name;
        return status;
    }

    private object PlcSimStartRoute(JsonElement root)
    {
        var runtime = EnsurePlcSim();
        if (runtime is null) return new { ok = false, error = _plcSimError };
        var request = PlcSimStartRequest.FromJson(root);
        // 多适配器模式且未指定网卡时自动挑一块最“本地”的：实例只会出现在那块网卡的网络上。
        if (string.IsNullOrWhiteSpace(request.Adapter) && string.Equals(request.NetworkMode ?? PlcSimRuntime.DefaultNetworkMode, "TCPIPMultipleAdapter", StringComparison.OrdinalIgnoreCase))
            request.Adapter = PlcSimRuntime.PickDefaultAdapter(runtime.Describe().NetInterfaces)?.Name;
        var operation = runtime.Start(request);
        _heldInstanceName = runtime.HeldInstanceName;
        operation.EnvironmentNotes = runtime.Describe().Notes;
        return operation;
    }

    private object PlcSimOperateRoute(JsonElement root)
    {
        var runtime = EnsurePlcSim();
        if (runtime is null) return new { ok = false, error = _plcSimError };
        var action = GetString(root, "action") ?? "";
        if (action.Length == 0) return new { ok = false, error = "action required: run | stop | memoryReset | powerOff | unregister | ipSuite" };
        var op = runtime.Operate(action, GetString(root, "ip"), GetString(root, "mask"), GetString(root, "gateway"));
        _heldInstanceName = runtime.HeldInstanceName;
        return op;
    }

    private object PlcSimReadRoute(JsonElement root)
    {
        var runtime = EnsurePlcSim();
        if (runtime is null) return new { ok = false, error = _plcSimError };
        return runtime.Read(GetString(root, "tag") ?? "", GetString(root, "dataType"));
    }

    // ---------------------------------------------------------------------
    // 下载 / OPC UA
    // ---------------------------------------------------------------------

    private object OnlineConfigRoute(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        return OnlineService.DescribeConfiguration(_connection!, _projects!);
    }

    private object OnlineScanRoute(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        return OnlineService.Scan(_connection!, _projects!);
    }

    private object SetCpuAddressRoute(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var ip = GetString(root, "ip") ?? "";
        if (ip.Length == 0) return new { ok = false, error = "ip required" };
        var result = OnlineService.SetCpuAddress(_connection!, _projects!, ip, GetString(root, "mask"));
        if (result.Ok) _hardwareDirty = true;
        return result;
    }

    private object OpcUaRoute(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        bool? enable = root.TryGetProperty("enable", out var flag) && flag.ValueKind is JsonValueKind.True or JsonValueKind.False
            ? flag.GetBoolean()
            : null;
        if (enable is null) return new { ok = false, error = "enable (true|false) required" };
        var result = OnlineService.SetOpcUaServer(_connection!, _projects!, enable.Value);
        if (result.Ok) _hardwareDirty = true;
        return result;
    }

    /// <summary>
    /// 下载到仿真或真机。可选 simulationAddress {ip, mask} 只在本次下载期间替换 CPU 地址：
    /// 仿真实例必须落在映射网卡所在子网才连得上，而工程地址是用户的现场意图，不能被仿真改写。
    /// 替换 → 硬件编译 → 下载 → 无论成败都恢复原地址（恢复后硬件标记为待编译，下次下载前再编）。
    /// </summary>
    private object DownloadRoute(JsonElement root)
    {
        EnsureCore();
        EnsureOpen(root);
        var request = DownloadRequest.FromJson(root);
        CpuAddressResult? simulationAddress = null;
        OpcUaServerResult? opcUa = null;
        CompilePlcResult? hardwareCompile = null;
        object? simulationSupport = null;
        object? softwareCompile = null;
        PlcSimConnectionDiagnosis? connection = null;

        // 下载到仿真实例的前提：工程必须勾选“编译块时支持仿真”（S7-PLCSIM Advanced 手册 3.6 / 6.1.3），
        // Openness 新建的工程默认是关的。关着就临时打开并重编软件；工程关的时候不保存，不会写回用户的工程。
        if (string.Equals(request.Target, "plcsim", StringComparison.OrdinalIgnoreCase))
        {
            var support = _projects!.SimulationSupport(enable: true);
            simulationSupport = new { support.Ok, support.Enabled, support.Changed, support.Error };
            if (!support.Ok || !support.Enabled) return new { ok = false, stage = "simulationSupport", simulationSupport };
            if (support.Changed)
            {
                var compiled = _blocks!.CompilePlcSoftwareStrict();
                softwareCompile = new { compiled.Ok, compile = compiled };
                if (!compiled.Ok) return new { ok = false, stage = "softwareCompile", simulationSupport, softwareCompile };
            }
        }

        string? restoreIp = null, restoreMask = null;
        var overrideIp = GetNestedString(root, "simulationAddress", "ip");
        if (!string.IsNullOrWhiteSpace(overrideIp))
        {
            var current = OnlineService.GetCpuAddress(_connection!, _projects!);
            if (!current.Ok) return new { ok = false, stage = "simulationAddress", cpuAddress = current };
            restoreIp = current.Ip;
            restoreMask = current.Mask;
            simulationAddress = OnlineService.SetCpuAddress(_connection!, _projects!, overrideIp!, GetNestedString(root, "simulationAddress", "mask"));
            if (!simulationAddress.Ok) return new { ok = false, stage = "simulationAddress", cpuAddress = simulationAddress };
            _hardwareDirty = true;
        }

        try
        {
            if (root.TryGetProperty("enableOpcUa", out var flag) && flag.ValueKind is JsonValueKind.True or JsonValueKind.False)
            {
                opcUa = OnlineService.SetOpcUaServer(_connection!, _projects!, flag.GetBoolean());
                if (!opcUa.Ok) return new { ok = false, stage = "opcUa", opcUa };
                _hardwareDirty = true;
            }

            // 地址 / OPC UA 改过（含上次下载后恢复的地址）就要先编译硬件；也可由调用方显式要求。
            var compileRequested = _hardwareDirty
                                   || (root.TryGetProperty("compileHardware", out var ch) && ch.ValueKind == JsonValueKind.True);
            if (compileRequested)
            {
                hardwareCompile = OnlineService.CompileHardware(_connection!, _projects!);
                if (!hardwareCompile.Ok)
                    return new { ok = false, stage = "hardwareCompile", hardwareCompile };
                _hardwareDirty = false;
            }

            var download = OnlineService.Download(_connection!, _projects!, request);
            if (!download.Ok && _plcSim is not null
                && (download.Error?.Message ?? "").IndexOf("Connect to module", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                // TIA 的 Connect to module failed 太笼统：从 PLCSIM 虚拟网卡直接连一次实例，把“地址 / 子网不对”
                // 和“仿真器不应答识别读取”区分开（2026-12-06 实测，后者才是本机下载失败的真因）。
                connection = _plcSim.DiagnoseConnection();
                download.Notes.Add("connection_diagnosis: " + connection.Message);
            }
            // OPC UA 端点只在下载成功时给；地址取实例实际拿到的那个（临时仿真地址，否则工程地址），
            // 不用 targetAddress——它可能是 Openness 不接受的 MAC 文本。
            var targetIp = simulationAddress?.Ip;
            if (string.IsNullOrWhiteSpace(targetIp)
                && !string.Equals(request.Target, "plcsim", StringComparison.OrdinalIgnoreCase)
                && IPAddress.TryParse(request.TargetAddress ?? "", out _))
            {
                targetIp = request.TargetAddress;
            }
            var opcUaEndpoint = download.Ok
                ? $"opc.tcp://{targetIp ?? OnlineService.GetCpuAddress(_connection!, _projects!).Ip}:{opcUa?.Port ?? 4840}"
                : null;
            return new
            {
                download.Ok,
                download,
                opcUaEndpoint,
                opcUa,
                hardwareCompile,
                softwareCompile,
                simulationSupport,
                connection,
                cpuAddress = OnlineService.GetCpuAddress(_connection!, _projects!),
                simulationAddress,
                plcSimInstance = _plcSim?.Describe().HeldInstance,
            };
        }
        finally
        {
            if (restoreIp is not null)
            {
                OnlineService.SetCpuAddress(_connection!, _projects!, restoreIp, restoreMask);
                _hardwareDirty = true;
            }
        }
    }

    private static string? GetNestedString(JsonElement root, string parent, string name) =>
        root.TryGetProperty(parent, out var nested) && nested.ValueKind == JsonValueKind.Object ? GetString(nested, name) : null;

    private void EnsureOpen(JsonElement root)
    {
        var project = GetString(root, "project");
        if (!string.IsNullOrWhiteSpace(project)
            && !string.Equals(_openProjectPath, project, StringComparison.OrdinalIgnoreCase))
        {
            Open(root);
        }
        if (_projects?.Project is null)
            throw new InvalidOperationException("no project open");
    }

    private static string? GetString(JsonElement root, string name)
    {
        if (root.TryGetProperty(name, out var el) && el.ValueKind == JsonValueKind.String)
            return el.GetString();
        return null;
    }

    private static string ReadBody(HttpListenerRequest req)
    {
        using var reader = new StreamReader(req.InputStream, req.ContentEncoding);
        return reader.ReadToEnd();
    }

    private static void WriteJson(HttpListenerContext ctx, int code, object payload)
    {
        var json = JsonSerializer.Serialize(payload, JsonDefaults.Options);
        var bytes = Encoding.UTF8.GetBytes(json);
        ctx.Response.StatusCode = code;
        ctx.Response.ContentType = "application/json; charset=utf-8";
        ctx.Response.ContentLength64 = bytes.Length;
        ctx.Response.OutputStream.Write(bytes, 0, bytes.Length);
        ctx.Response.Close();
    }

    public void Dispose()
    {
        _running = false;
        try { _listener.Stop(); } catch { /* ignore */ }
        try { _listener.Close(); } catch { /* ignore */ }
        _signal.Set();
        try { _plcSim?.Dispose(); } catch { /* ignore */ }
        try { _projects?.CloseProject(); } catch { /* ignore */ }
        try { _connection?.Dispose(); } catch { /* ignore */ }
    }
}
