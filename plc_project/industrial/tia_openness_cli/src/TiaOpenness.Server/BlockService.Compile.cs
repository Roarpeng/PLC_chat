using System.Collections;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>Lists and exports PLC blocks (OB / FB / FC / DB) via Openness.</summary>

/// <summary>PLC compilation and compiler diagnostic extraction.</summary>
public sealed partial class BlockService
{
    /// <summary>Public wrapper so full-surface export can compile before walking groups.</summary>
    public string CompilePlcSoftware() => TryCompilePlcSoftware();

    /// <summary>
    /// Fail-closed compile for writeback. If ICompilable is unreachable, Ok=false
    /// with code compile_api_unavailable — callers must not archive .zap.
    /// </summary>
    /// <summary>
    /// 单块(或多块,'|' 分隔)编译:块对象自身实现 ICompilable,直接调其 Compile()。
    /// PlcSoftware 整机编译的 CompilerResult.Messages 只有计数与总结(真机实测),
    /// 单块编译的 Messages 才带逐条 Path/行号/文本——设备级编译排障的唯一通道。
    /// </summary>

    /// <summary>
    /// Fail-closed compile for writeback. If ICompilable is unreachable, Ok=false
    /// with code compile_api_unavailable — callers must not archive .zap.
    /// </summary>
    /// <summary>
    /// 单块(或多块,'|' 分隔)编译:块对象自身实现 ICompilable,直接调其 Compile()。
    /// PlcSoftware 整机编译的 CompilerResult.Messages 只有计数与总结(真机实测),
    /// 单块编译的 Messages 才带逐条 Path/行号/文本——设备级编译排障的唯一通道。
    /// </summary>
    public List<CompilePlcResult> CompileBlocksStrict(string blockNames)
    {
        var results = new List<CompilePlcResult>();
        if (_projects.PlcSoftware is null)
        {
            results.Add(new CompilePlcResult
            {
                Ok = false,
                ApiAvailable = false,
                Error = new ToolError { Code = "invalid_argument", Message = "No project open. Call tia.open_project first." },
            });
            return results;
        }
        // 收集全部块(名→对象),一次遍历复用
        var byName = new Dictionary<string, object>(StringComparer.OrdinalIgnoreCase);
        foreach (var (group, _) in EnumerateBlockRoots())
        {
            if (GetProp(group, "Blocks") is not IEnumerable blocks) continue;
            foreach (var b in blocks)
            {
                var n = GetPropString(b, "Name");
                if (!string.IsNullOrWhiteSpace(n) && !byName.ContainsKey(n!)) byName[n!] = b;
            }
        }
        foreach (var raw in blockNames.Split('|'))
        {
            var name = raw.Trim();
            if (name.Length == 0) continue;
            if (!byName.TryGetValue(name, out var block))
            {
                results.Add(new CompilePlcResult
                {
                    Ok = false,
                    ApiAvailable = false,
                    BlockName = name,
                    Error = new ToolError { Code = "not_found", Message = $"Block '{name}' not found." },
                });
                continue;
            }
            try
            {
                var compile = block.GetType().GetMethod("Compile", Type.EmptyTypes);
                if (compile is null)
                {
                    results.Add(new CompilePlcResult
                    {
                        Ok = false,
                        ApiAvailable = false,
                        BlockName = name,
                        Error = new ToolError { Code = "compile_api_unavailable", Message = $"Block '{name}' does not expose Compile()." },
                    });
                    continue;
                }
                var result = compile.Invoke(block, null);
                var state = GetProp(result, "State")?.ToString() ?? "?";
                var errCount = GetProp(result, "ErrorCount")?.ToString() ?? "?";
                var warnCount = GetProp(result, "WarningCount")?.ToString() ?? "?";
                var failed = ParseCount(errCount) is > 0
                    || state.IndexOf("Error", StringComparison.OrdinalIgnoreCase) >= 0
                    || state.IndexOf("Fail", StringComparison.OrdinalIgnoreCase) >= 0;
                var message = $"Block '{name}' State={state} errors={errCount} warnings={warnCount}";
                results.Add(new CompilePlcResult
                {
                    Ok = !failed,
                    ApiAvailable = true,
                    BlockName = name,
                    State = state,
                    ErrorCount = ParseCount(errCount),
                    WarningCount = ParseCount(warnCount),
                    InconsistentBlocks = ExtractInconsistentNames(result),
                    Message = message,
                    Error = failed
                        ? new ToolError { Code = "block_compile_failed", Message = message, CompilerErrors = ExtractCompilerErrorEntries(result) }
                        : null,
                });
            }
            catch (Exception ex)
            {
                results.Add(new CompilePlcResult
                {
                    Ok = false,
                    ApiAvailable = false,
                    BlockName = name,
                    Error = new ToolError { Code = "compile_api_unavailable", Message = $"Block '{name}' compile threw: {Unwrap(ex).Message}" },
                });
            }
        }
        return results;
    }

    public CompilePlcResult CompilePlcSoftwareStrict()
    {
        if (_projects.PlcSoftware is null)
        {
            return new CompilePlcResult
            {
                Ok = false,
                ApiAvailable = false,
                Error = new ToolError
                {
                    Code = "invalid_argument",
                    Message = "No project open. Call tia.open_project first.",
                },
            };
        }

        try
        {
            var invoked = InvokeCompile(_projects.PlcSoftware);
            if (!invoked.ApiAvailable)
            {
                return new CompilePlcResult
                {
                    Ok = false,
                    ApiAvailable = false,
                    Message = invoked.Note,
                    Error = new ToolError
                    {
                        Code = "compile_api_unavailable",
                        Message = invoked.Note
                            + " Fail closed: do not archive .zap. Openness compile requires Windows HostGateway + TIA.",
                    },
                };
            }

            var errCount = ParseCount(invoked.ErrorCount);
            var warnCount = ParseCount(invoked.WarningCount);
            var state = invoked.State ?? "?";
            var failed = errCount is > 0
                || state.IndexOf("Error", StringComparison.OrdinalIgnoreCase) >= 0
                || state.IndexOf("Fail", StringComparison.OrdinalIgnoreCase) >= 0;
            var message = $"Compile State={state} errors={invoked.ErrorCount} warnings={invoked.WarningCount}";
            return new CompilePlcResult
            {
                Ok = !failed,
                ApiAvailable = true,
                State = state,
                ErrorCount = errCount,
                WarningCount = warnCount,
                Messages = invoked.Messages,
                InconsistentBlocks = failed ? CollectInconsistentBlockNames() : invoked.Inconsistent,
                Message = message,
                Error = failed
                    ? new ToolError
                    {
                        Code = "compile_failed",
                        Message = message + (
                            invoked.Inconsistent.Count == 0
                                ? ""
                                : " inconsistent=" + string.Join(", ", invoked.Inconsistent)),
                        // 逐条编译错误(Path/行号/文本)——只有总数无从修起;
                        // Python 提取层按 compilerErrors 键渲染(与 generate 同约定)
                        CompilerErrors = invoked.ErrorEntries,
                    }
                    : null,
            };
        }
        catch (Exception ex)
        {
            return new CompilePlcResult
            {
                Ok = false,
                ApiAvailable = false,
                Error = new ToolError
                {
                    Code = "compile_api_unavailable",
                    Message = "Compile threw: " + Unwrap(ex).Message
                        + " Fail closed: do not archive .zap.",
                },
            };
        }
    }

    /// <summary>
    /// Best-effort PLC software compile via Openness ICompilable (reflection).
    /// Returns a short status note; never throws. Used on export only.
    /// </summary>

    /// <summary>
    /// Best-effort PLC software compile via Openness ICompilable (reflection).
    /// Returns a short status note; never throws. Used on export only.
    /// </summary>
    private string TryCompilePlcSoftware()
    {
        if (_projects.PlcSoftware is null) return "Compile skipped: no PLC software.";
        try
        {
            var invoked = InvokeCompile(_projects.PlcSoftware);
            return invoked.Note;
        }
        catch (Exception ex)
        {
            return "Compile skipped: " + Unwrap(ex).Message;
        }
    }

    private readonly record struct CompileInvoke(
        bool ApiAvailable,
        string Note,
        string? State,
        string? ErrorCount,
        string? WarningCount,
        List<string> Inconsistent,
        List<string>? ErrorEntries,
        List<CompileMessageItem> Messages);

    /// <summary>Recursively collect compiler warning and error messages with source locations.</summary>

    /// <summary>Recursively collect compiler warning and error messages with source locations.</summary>
    internal static List<CompileMessageItem> ExtractCompilerMessages(object? result)
    {
        var found = new List<CompileMessageItem>();
        if (result is null) return found;
        var roots = GetProp(result, "Messages") ?? GetProp(result, "CompilerMessages") ?? GetProp(result, "Errors");
        if (roots is IEnumerable items && roots is not string) Walk(items, 0);
        return found;

        void Walk(IEnumerable messages, int depth)
        {
            if (depth > 16) return;
            foreach (var item in messages)
            {
                if (item is null || found.Count >= 200) break;
                var state = StringProp(item, "State") ?? "";
                var description = StringProp(item, "Description")
                    ?? StringProp(item, "Message") ?? StringProp(item, "Text") ?? "";
                if ((state.IndexOf("Warning", StringComparison.OrdinalIgnoreCase) >= 0
                     || state.IndexOf("Error", StringComparison.OrdinalIgnoreCase) >= 0)
                    && !string.IsNullOrWhiteSpace(description)
                    && !description.TrimStart().StartsWith("Compiling finished", StringComparison.OrdinalIgnoreCase))
                {
                    found.Add(new CompileMessageItem
                    {
                        State = state,
                        Path = StringProp(item, "Path") ?? "",
                        Line = StringProp(item, "LineNumber") ?? StringProp(item, "Line") ?? "",
                        Description = description,
                    });
                }
                var nested = GetProp(item, "Messages") ?? GetProp(item, "CompilerMessages")
                    ?? GetProp(item, "ChildMessages");
                if (nested is IEnumerable children && nested is not string) Walk(children, depth + 1);
            }
        }
    }

    /// <summary>
    /// 编译结果逐条错误(反射读 CompilerResult.Errors 集合,每条 Path/LineNumber/Text)。
    /// 只有序号没有条目时,69 个错误无从修起(真机 V16 案例:inconsistentBlocks
    /// 只含总结文本);与 GenerateBlocksFromSource 的 compilerErrors 同一约定。
    /// </summary>

    /// <summary>
    /// 编译结果逐条错误(反射读 CompilerResult.Errors 集合,每条 Path/LineNumber/Text)。
    /// 只有序号没有条目时,69 个错误无从修起(真机 V16 案例:inconsistentBlocks
    /// 只含总结文本);与 GenerateBlocksFromSource 的 compilerErrors 同一约定。
    /// </summary>
    private static List<string>? ExtractCompilerErrorEntries(object? result)
    {
        if (result is null) return null;
        var found = new List<string>();
        foreach (var prop in result.GetType().GetProperties(BindingFlags.Public | BindingFlags.Instance))
        {
            if (!prop.CanRead || prop.GetIndexParameters().Length > 0) continue;
            // Openness CompilerResult 的逐条消息集合叫 Messages(条目 Path/Description/
            // Message;ExtractInconsistentNames 同源),兼容 Errors/CompilerMessages 别名
            if (!string.Equals(prop.Name, "Messages", StringComparison.OrdinalIgnoreCase)
                && !string.Equals(prop.Name, "CompilerMessages", StringComparison.OrdinalIgnoreCase)
                && !string.Equals(prop.Name, "Errors", StringComparison.OrdinalIgnoreCase)) continue;
            if (prop.PropertyType == typeof(string) || !typeof(IEnumerable).IsAssignableFrom(prop.PropertyType)) continue;
            if (prop.GetValue(result) is not IEnumerable items) continue;
            foreach (var item in items)
            {
                if (item is null || found.Count >= 100) break;
                var path = StringProp(item, "Path");
                var line = StringProp(item, "LineNumber") ?? StringProp(item, "Line");
                var text = StringProp(item, "Description")
                    ?? StringProp(item, "Message")
                    ?? StringProp(item, "Text");
                if (text is null) continue;
                var file = string.IsNullOrEmpty(path) ? "" : System.IO.Path.GetFileName(path) + " ";
                found.Add(string.IsNullOrEmpty(line)
                    ? $"{file}{text}"
                    : $"{file}行 {line}: {text}");
            }
        }
        return found.Count > 0 ? found : null;
    }

    private static CompileInvoke InvokeCompile(object plc)
    {
        MethodInfo? getService = null;
        foreach (var m in plc.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance))
        {
            if (m.Name == "GetService" && m.IsGenericMethodDefinition && m.GetParameters().Length == 0)
            {
                getService = m;
                break;
            }
        }
        if (getService is null)
        {
            return new CompileInvoke(false, "Compile skipped: GetService not found.", null, null, null, new(), null, new());
        }

        Type? iCompilable = plc.GetType().Assembly.GetType("Siemens.Engineering.Compiler.ICompilable");
        if (iCompilable is null)
        {
            foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
            {
                iCompilable = asm.GetType("Siemens.Engineering.Compiler.ICompilable");
                if (iCompilable is not null) break;
            }
        }
        if (iCompilable is null)
        {
            return new CompileInvoke(false, "Compile skipped: ICompilable type not found.", null, null, null, new(), null, new());
        }

        var service = getService.MakeGenericMethod(iCompilable).Invoke(plc, null);
        if (service is null)
        {
            return new CompileInvoke(false, "Compile skipped: ICompilable service null.", null, null, null, new(), null, new());
        }

        var compile = service.GetType().GetMethod("Compile", Type.EmptyTypes);
        if (compile is null)
        {
            return new CompileInvoke(false, "Compile skipped: Compile() not found.", null, null, null, new(), null, new());
        }

        var result = compile.Invoke(service, null);
        var state = GetProp(result, "State")?.ToString() ?? "?";
        var errCount = GetProp(result, "ErrorCount")?.ToString() ?? "?";
        var warnCount = GetProp(result, "WarningCount")?.ToString() ?? "?";
        var inconsistent = ExtractInconsistentNames(result);
        return new CompileInvoke(
            true,
            $"Compile State={state} errors={errCount} warnings={warnCount}",
            state,
            errCount,
            warnCount,
            inconsistent,
            ExtractCompilerErrorEntries(result),
            ExtractCompilerMessages(result));
    }

    /// <summary>
    /// 编译失败后巡检全部块的 IsConsistent=false 名单。CompilerResult.Messages 只给
    /// 计数与总结(真机实测:69 errors 仅 2 条汇总消息),逐块罪魁只能从这里拿。
    /// 枚举姿势与 CollectBlocks 同款:Blocks/Groups 组合对象本身即 IEnumerable。
    /// </summary>

    /// <summary>
    /// 编译失败后巡检全部块的 IsConsistent=false 名单。CompilerResult.Messages 只给
    /// 计数与总结(真机实测:69 errors 仅 2 条汇总消息),逐块罪魁只能从这里拿。
    /// 枚举姿势与 CollectBlocks 同款:Blocks/Groups 组合对象本身即 IEnumerable。
    /// </summary>
    private List<string> CollectInconsistentBlockNames()
    {
        var names = new List<string>();
        foreach (var (group, _) in EnumerateBlockRoots())
        {
            CollectInconsistent(group, names);
        }
        return names;
    }

    private void CollectInconsistent(object group, List<string> sink)
    {
        if (GetProp(group, "Blocks") is IEnumerable blocks)
        {
            foreach (var block in blocks)
            {
                // 仅明确 IsConsistent==false 才记名:属性缺失(null)不视为不一致
                if (GetProp(block, "IsConsistent") is not false) continue;
                var name = GetPropString(block, "Name");
                if (!string.IsNullOrWhiteSpace(name) && sink.Count < 200)
                {
                    sink.Add(name!);
                }
            }
        }
        if (GetProp(group, "Groups") is IEnumerable groups)
        {
            foreach (var child in groups)
            {
                CollectInconsistent(child, sink);
            }
        }
    }

    private static List<string>? CollectCompilerErrors(Exception root)
    {
        var found = new List<string>();
        for (Exception? cur = root; cur is not null && found.Count < 50; cur = cur.InnerException)
        {
            foreach (var prop in cur.GetType().GetProperties(BindingFlags.Public | BindingFlags.Instance))
            {
                if (!prop.CanRead || prop.GetIndexParameters().Length > 0) continue;
                if (!string.Equals(prop.Name, "CompilerErrors", StringComparison.OrdinalIgnoreCase) &&
                    !string.Equals(prop.Name, "Errors", StringComparison.OrdinalIgnoreCase)) continue;
                if (prop.PropertyType == typeof(string) || !typeof(IEnumerable).IsAssignableFrom(prop.PropertyType)) continue;
                if (prop.GetValue(cur) is not IEnumerable items) continue;
                foreach (var item in items)
                {
                    if (item is null || found.Count >= 50) break;
                    var path = StringProp(item, "Path");
                    var line = StringProp(item, "LineNumber") ?? StringProp(item, "Line");
                    var text = StringProp(item, "Text") ?? StringProp(item, "Description") ?? StringProp(item, "Message");
                    if (text is null) continue;
                    var file = string.IsNullOrEmpty(path) ? "" : System.IO.Path.GetFileName(path) + " ";
                    found.Add(string.IsNullOrEmpty(line)
                        ? $"{file}{text}"
                        : $"{file}行 {line}: {text}");
                }
            }
        }
        return found.Count > 0 ? found : null;
    }

    private static List<string> ExtractInconsistentNames(object? compileResult)
    {
        var names = new List<string>();
        if (compileResult is null) return names;
        var messages = GetProp(compileResult, "Messages") ?? GetProp(compileResult, "CompilerMessages");
        if (messages is not IEnumerable enumerable || enumerable is string) return names;
        foreach (var item in enumerable)
        {
            if (item is null) continue;
            var path = GetPropString(item, "Path")
                ?? GetPropString(item, "Description")
                ?? GetPropString(item, "Message")
                ?? item.ToString();
            if (string.IsNullOrWhiteSpace(path)) continue;
            if (path!.IndexOf("Inconsistent", StringComparison.OrdinalIgnoreCase) < 0
                && path.IndexOf("error", StringComparison.OrdinalIgnoreCase) < 0)
            {
                continue;
            }
            names.Add(path);
            if (names.Count >= 32) break;
        }
        return names;
    }

    private static List<string> ExtractImportedNames(object? imported)
    {
        var names = new List<string>();
        if (imported is null) return names;

        if (imported is IEnumerable enumerable and not string)
        {
            foreach (var item in enumerable)
            {
                if (item is null) continue;
                // Import may return PlcBlock directly or a result wrapper with .Name / .ImportedObject.
                var name = GetPropString(item, "Name");
                if (string.IsNullOrWhiteSpace(name))
                {
                    var nested = GetProp(item, "ImportedObject") ?? GetProp(item, "Object");
                    name = GetPropString(nested, "Name");
                }
                if (!string.IsNullOrWhiteSpace(name)) names.Add(name!);
            }
            return names;
        }

        var single = GetPropString(imported, "Name");
        if (!string.IsNullOrWhiteSpace(single)) names.Add(single!);
        return names;
    }
}
