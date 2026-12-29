using System.Collections;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>Lists and exports PLC blocks (OB / FB / FC / DB) via Openness.</summary>

/// <summary>Reflection, safety heuristics, and diagnostic formatting helpers.</summary>
public sealed partial class BlockService
{
    private static bool ContainsIgnoreCase(string haystack, string needle) =>
        haystack.IndexOf(needle, StringComparison.OrdinalIgnoreCase) >= 0;

    private static string? NormalizeTypeFilter(string? typeFilter)
    {
        if (string.IsNullOrWhiteSpace(typeFilter) || typeFilter!.Trim() == "*") return null;
        var t = typeFilter.Trim().ToUpperInvariant();
        if (!SupportedTypes.Contains(t))
        {
            throw new ArgumentException($"Unsupported block type '{typeFilter}'. Use OB, FB, FC, or DB.");
        }
        return t;
    }

    private static ExportBlockResult FailExport(string code, string message) => new()
    {
        Ok = false,
        Error = new ToolError { Code = code, Message = message },
    };

    private static ImportBlockResult FailImport(string code, string message) => new()
    {
        Ok = false,
        Error = new ToolError { Code = code, Message = message },
    };

    private static GenerateFromSourceResult FailGenerate(string code, string message) => new()
    {
        Ok = false,
        Error = new ToolError { Code = code, Message = message },
        Api = "ExternalSourceGroup.ExternalSources.CreateFromFile + GenerateBlocksFromSource",
    };

    /// <summary>
    /// GenerateBlocksFromSource 失败的增强序列化:除最外层 Message 外,携带
    /// InnerException 全链(innerMessages)与编译错误集合(compilerErrors,
    /// 反射提取,不依赖 Openness 编译期类型)。只发 Message 会把行号级 SCL
    /// 诊断全部丢失(真机 FB1080 案例实测;Python 提取层按同名字段渲染)。
    /// </summary>

    /// <summary>
    /// GenerateBlocksFromSource 失败的增强序列化:除最外层 Message 外,携带
    /// InnerException 全链(innerMessages)与编译错误集合(compilerErrors,
    /// 反射提取,不依赖 Openness 编译期类型)。只发 Message 会把行号级 SCL
    /// 诊断全部丢失(真机 FB1080 案例实测;Python 提取层按同名字段渲染)。
    /// </summary>
    private static GenerateFromSourceResult FailGenerateEx(string code, Exception ex)
    {
        var root = Unwrap(ex);
        return new GenerateFromSourceResult
        {
            Ok = false,
            Error = new ToolError
            {
                Code = code,
                Message = root.Message,
                InnerMessages = InnerChain(root),
                CompilerErrors = CollectCompilerErrors(root),
            },
            Api = "ExternalSourceGroup.ExternalSources.CreateFromFile + GenerateBlocksFromSource",
        };
    }

    private static List<string>? InnerChain(Exception root)
    {
        var messages = new List<string>();
        for (var cur = root.InnerException; cur is not null && messages.Count < 8; cur = cur.InnerException)
        {
            messages.Add(cur.Message);
        }
        if (messages.Count == 0)
        {
            // 无内部链时兜底附完整 ToString(含异常类型/消息/堆栈,截尾防膨胀):
            // TIA 部分生成失败不抛 EngineeringCompilerException,真实原因只在
            // 异常类型与堆栈里(真机 FB1080 案例:Message 戛然而止无任何诊断)。
            var full = root.ToString();
            if (full.Length > 2000)
            {
                full = full.Substring(0, 2000) + " …(截尾)";
            }
            messages.Add(full);
        }
        return messages.Count > 0 ? messages : null;
    }

    private static string? StringProp(object obj, string name)
    {
        var p = obj.GetType().GetProperty(name, BindingFlags.Public | BindingFlags.Instance);
        return p is not null && p.CanRead && p.GetIndexParameters().Length == 0
            ? p.GetValue(obj)?.ToString()
            : null;
    }

    private static GenerateSourceFromBlockResult FailGenerateSource(string code, string message) => new()
    {
        Ok = false,
        Api = OpennessMutate.ApiGenerateSource,
        Error = new ToolError { Code = code, Message = message },
    };

    /// <summary>F-OB / F-FB / F-FC / F-DB name heuristic (never write these bodies).</summary>

    /// <summary>F-OB / F-FB / F-FC / F-DB name heuristic (never write these bodies).</summary>
    public static bool LooksLikeSafetyName(string? name)
    {
        if (string.IsNullOrWhiteSpace(name)) return false;
        var n = name.Trim();
        if (n.StartsWith("F-", StringComparison.OrdinalIgnoreCase)) return true;
        if (n.StartsWith("F_", StringComparison.OrdinalIgnoreCase)) return true;
        var upper = n.ToUpperInvariant();
        return upper.StartsWith("FOB") || upper.StartsWith("FFB")
            || upper.StartsWith("FFC") || upper.StartsWith("FDB");
    }

    /// <summary>F-LAD / F-FBD / F-SCL / F-STL language heuristic.</summary>

    /// <summary>F-LAD / F-FBD / F-SCL / F-STL language heuristic.</summary>
    public static bool LooksLikeSafetyLanguage(string? language)
    {
        if (string.IsNullOrWhiteSpace(language)) return false;
        var u = language.Trim().ToUpperInvariant();
        return u.StartsWith("F-") || u.StartsWith("F_") || u is "FSCL" or "FLAD" or "FFBD" or "FSTL";
    }

    /// <summary>Scan SCL header / keywords for Safety/F-block units.</summary>

    /// <summary>Scan SCL header / keywords for Safety/F-block units.</summary>
    public static bool SclLooksLikeSafety(string? scl)
    {
        if (string.IsNullOrWhiteSpace(scl)) return false;
        if (Regex.IsMatch(scl, @"\bF-(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\b", RegexOptions.IgnoreCase))
        {
            return true;
        }
        foreach (Match m in Regex.Matches(
            scl,
            @"(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\s+""([^""]+)""",
            RegexOptions.IgnoreCase))
        {
            if (LooksLikeSafetyName(m.Groups[1].Value)) return true;
        }
        return false;
    }

    /// <summary>Scan SimaticML XML for F-block name / F-language / failsafe markers.</summary>

    /// <summary>Scan SimaticML XML for F-block name / F-language / failsafe markers.</summary>
    public static bool XmlLooksLikeSafety(string xmlPath)
    {
        try
        {
            var text = File.ReadAllText(xmlPath);
            if (Regex.IsMatch(text, @"<(?:ProgrammingLanguage)>\s*F[-_]", RegexOptions.IgnoreCase))
            {
                return true;
            }
            if (Regex.IsMatch(text, @"failsafe|f-runtime|safety\s+program", RegexOptions.IgnoreCase))
            {
                // Attribute noise is common; only treat as safety when a block name/lang also matches.
            }
            foreach (Match m in Regex.Matches(text, @"<Name>\s*([^<]+)\s*</Name>", RegexOptions.IgnoreCase))
            {
                if (LooksLikeSafetyName(m.Groups[1].Value.Trim())) return true;
            }
            return Regex.IsMatch(
                text,
                @"<(?:ProgrammingLanguage)>\s*(?:F-LAD|F-FBD|F-SCL|F-STL|FSCL|FLAD)\s*</",
                RegexOptions.IgnoreCase);
        }
        catch
        {
            return false;
        }
    }

    private static int? ParseCount(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw) || raw == "?") return null;
        return int.TryParse(raw, out var n) ? n : null;
    }

    private static string Sanitize(string name) =>
        Regex.Replace(name, @"[\\/:*?""<>|]", "_");

    private static Exception Unwrap(Exception ex) =>
        ex is TargetInvocationException { InnerException: { } inner } ? inner : ex;

    private static object? GetProp(object? obj, string name) =>
        obj?.GetType().GetProperty(name)?.GetValue(obj);

    private static string? GetPropString(object? obj, string name) =>
        GetProp(obj, name)?.ToString();
}
