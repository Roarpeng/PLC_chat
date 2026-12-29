using System.Collections;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>Lists and exports PLC blocks (OB / FB / FC / DB) via Openness.</summary>

/// <summary>Lists and exports PLC blocks (OB / FB / FC / DB) via Openness.</summary>
public sealed partial class BlockService
{
    private static readonly HashSet<string> SupportedTypes = new(StringComparer.OrdinalIgnoreCase)
    {
        "OB", "FB", "FC", "DB",
    };

    private readonly ProjectService _projects;

    public BlockService(ProjectService projects)
    {
        _projects = projects;
    }

    public ListBlocksResult ListBlocks(string? typeFilter = null)
    {
        if (_projects.PlcSoftware is null)
        {
            return new ListBlocksResult
            {
                Ok = false,
                Error = new ToolError
                {
                    Code = "invalid_argument",
                    Message = "No project open. Call tia.open_project first.",
                },
            };
        }

        try
        {
            var filter = NormalizeTypeFilter(typeFilter);
            var blocks = new List<BlockInfo>();
            var anyRoot = false;
            foreach (var (group, prefix) in EnumerateBlockRoots())
            {
                anyRoot = true;
                CollectBlocks(group, relative: prefix, blocks);
            }
            if (!anyRoot)
            {
                throw new InvalidOperationException("PlcSoftware.BlockGroup is null.");
            }

            if (filter is not null)
            {
                blocks = blocks.Where(b => string.Equals(b.Type, filter, StringComparison.OrdinalIgnoreCase)).ToList();
            }

            var byType = blocks
                .GroupBy(b => b.Type)
                .ToDictionary(g => g.Key, g => g.Count(), StringComparer.OrdinalIgnoreCase);

            return new ListBlocksResult
            {
                Ok = true,
                PlcName = _projects.PlcName,
                Count = blocks.Count,
                Blocks = blocks
                    .OrderBy(b => ExportRank(b.Type))
                    .ThenBy(b => b.Name, StringComparer.OrdinalIgnoreCase)
                    .ToList(),
                ByType = byType,
            };
        }
        catch (Exception ex)
        {
            return new ListBlocksResult
            {
                Ok = false,
                Error = new ToolError { Code = "openness_error", Message = Unwrap(ex).Message },
            };
        }
    }

    public ExportBlockResult ExportBlock(string blockName, string? exportPath = null, string? typeHint = null)
    {
        if (string.IsNullOrWhiteSpace(blockName))
        {
            return FailExport("invalid_argument", "block_name is required.");
        }

        if (_projects.PlcSoftware is null)
        {
            return FailExport("invalid_argument", "No project open. Call tia.open_project first.");
        }

        try
        {
            var match = FindBlockAnywhere(blockName.Trim(), typeHint);
            if (match.Block is null)
            {
                return FailExport("not_found", $"Block '{blockName}' not found.");
            }

            var consistent = GetProp(match.Block, "IsConsistent");
            if (consistent is bool ok && !ok)
            {
                return FailExport(
                    "inconsistent_blocks",
                    $"Block '{blockName}' IsConsistent=false. Inconsistent blocks and PLC data types (UDT) cannot be exported. Compile the PLC software in TIA Portal, then retry.");
            }

            var lang = GetProp(match.Block, "ProgrammingLanguage")?.ToString() ?? "";
            var knowHow = GetProp(match.Block, "IsKnowHowProtected") as bool? ?? false;
            var route = OpennessGuardrails.ClassifyExportRoute(lang, knowHow);

            if (route == OpennessGuardrails.RouteReadOnlyBlackBox)
            {
                return new ExportBlockResult
                {
                    Ok = true,
                    BlockName = match.Info!.Name,
                    BlockType = match.Info.Type,
                    ExportPath = "",
                    Message = $"Block '{blockName}' is classified as ReadOnly_BlackBox ({lang}, KnowHow={knowHow}). Export skipped for safety/protection.",
                };
            }

            var outPath = string.IsNullOrWhiteSpace(exportPath)
                ? Path.Combine(Path.GetTempPath(), "researchos-tia-export", Sanitize(blockName) + (route == OpennessGuardrails.RoutePlainSource ? (string.Equals(match.Info.Type, "DB", StringComparison.OrdinalIgnoreCase) ? ".db" : ".scl") : ".xml"))
                : Path.GetFullPath(exportPath);

            var dir = Path.GetDirectoryName(outPath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

            if (route == OpennessGuardrails.RoutePlainSource)
            {
                var plainPath = Path.ChangeExtension(outPath, string.Equals(match.Info.Type, "DB", StringComparison.OrdinalIgnoreCase) ? ".db" : ".scl");
                var (reason, api) = OpennessMutate.TryGenerateSourceFromBlocks(match.Block, plainPath);
                if (reason is null)
                {
                    return new ExportBlockResult
                    {
                        Ok = true,
                        BlockName = match.Info!.Name,
                        BlockType = match.Info.Type,
                        ExportPath = plainPath,
                        Message = $"Block exported as plain source ({lang}) via {api}.",
                    };
                }
            }

            var exportOptionsType = match.Block.GetType().Assembly.GetType("Siemens.Engineering.ExportOptions")
                ?? throw new InvalidOperationException("ExportOptions type not found.");
            var withDefaults = Enum.Parse(exportOptionsType, "WithDefaults");

            var export = match.Block.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
                .FirstOrDefault(m =>
                    m.Name == "Export" &&
                    m.GetParameters().Length == 2);

            if (export is null)
            {
                return FailExport("dependency_unavailable", "Block.Export(FileInfo, ExportOptions) not found.");
            }

            var fileInfoType = export.GetParameters()[0].ParameterType;
            var fileInfo = Activator.CreateInstance(fileInfoType, outPath)!;
            export.Invoke(match.Block, new[] { fileInfo, withDefaults });

            return new ExportBlockResult
            {
                Ok = true,
                BlockName = match.Info!.Name,
                BlockType = match.Info.Type,
                ExportPath = outPath,
                Message = "Block exported as SimaticML XML.",
            };
        }
        catch (Exception ex)
        {
            var msg = Unwrap(ex).Message;
            var code = msg.IndexOf("Inconsistent", StringComparison.OrdinalIgnoreCase) >= 0
                ? "inconsistent_blocks"
                : "openness_error";
            return FailExport(code, msg);
        }
    }

    /// <summary>
    /// Import a SimaticML block XML via BlockGroup.Blocks.Import(FileInfo, ImportOptions).
    /// Does not save the project — call ProjectService.SaveProject afterwards.
    /// </summary>

    /// <summary>Export all OB/FB/FC/DB blocks under exportDir/Blocks (and nested groups).</summary>
    public ExportBlockResult ExportAllBlocks(string exportDir, bool skipCompile = false)
    {
        if (_projects.PlcSoftware is null)
        {
            return FailExport("invalid_argument", "No project open. Call tia.open_project first.");
        }

        try
        {
            var root = Path.GetFullPath(exportDir);
            var blocksDir = Path.Combine(root, "Blocks");
            Directory.CreateDirectory(blocksDir);

            // Openness refuses inconsistent blocks; compile software first when the API allows
            // (unless caller opted out via --skip-compile).
            long compileMs = 0;
            string? compileNote;
            if (skipCompile)
            {
                compileNote = "Compile skipped by --skip-compile";
            }
            else
            {
                var compileSw = System.Diagnostics.Stopwatch.StartNew();
                compileNote = TryCompilePlcSoftware();
                compileSw.Stop();
                compileMs = compileSw.ElapsedMilliseconds;
            }

            var listSw = System.Diagnostics.Stopwatch.StartNew();
            var listed = ListBlocks();
            listSw.Stop();
            if (!listed.Ok)
            {
                return FailExport(listed.Error?.Code ?? "openness_error", listed.Error?.Message ?? "list failed");
            }

            var journalPath = Path.Combine(root, "_exported.jsonl");
            File.WriteAllText(journalPath, string.Empty, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));

            var exportSw = System.Diagnostics.Stopwatch.StartNew();
            var exported = 0;
            var failures = new List<string>();
            var skipped = new List<ExportSkip>();
            var listedUnits = new List<object>();
            var knowHowCount = listed.Blocks.Count(b => b.KnowHowProtected);
            // Serial Export on one Portal (COM/STA). Order OB → FB/FC → DB so Python
            // can start parsing program blocks while DBs are still exporting.
            // Every listed block is recorded with an explicit status — never omitted.
            var ordered = listed.Blocks
                .Where(info => info.Type is "OB" or "FB" or "FC" or "DB")
                .OrderBy(info => ExportRank(info.Type))
                .ThenBy(info => info.Name, StringComparer.OrdinalIgnoreCase)
                .ToList();
            var exportedKeys = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var info in ordered)
            {
                var key = info.Path ?? info.Name;
                var relative = string.IsNullOrWhiteSpace(info.Path)
                    ? info.Name
                    : info.Path!.Replace('/', Path.DirectorySeparatorChar);
                var target = Path.Combine(blocksDir, Sanitize(relative) + ".xml");
                var dir = Path.GetDirectoryName(target);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                var one = ExportBlock(key, target, info.Type);
                exportedKeys.Add(key);
                if (one.Ok)
                {
                    exported++;
                    AppendExportJournal(journalPath, info, target, ok: true, error: null);
                    listedUnits.Add(new
                    {
                        name = info.Name,
                        type = info.Type,
                        status = "exported",
                        reason = "",
                        detail = "",
                        knowHow = info.KnowHowProtected,
                    });
                }
                else
                {
                    var err = one.Error?.Message ?? "export failed";
                    var reason = OpennessExport.ClassifySkipReason(err);
                    var status = reason is "know_how" or "no_export" or "no_import"
                        or "password_protected" or "safety_login"
                        ? "skipped"
                        : "failed";
                    failures.Add($"{info.Name}:{err}");
                    skipped.Add(new ExportSkip
                    {
                        Category = "blocks",
                        Name = info.Name,
                        Reason = reason,
                        Detail = err,
                    });
                    AppendExportJournal(journalPath, info, target, ok: false, error: err);
                    listedUnits.Add(new
                    {
                        name = info.Name,
                        type = info.Type,
                        status,
                        reason,
                        detail = err,
                        knowHow = info.KnowHowProtected,
                    });
                }
            }
            foreach (var info in listed.Blocks)
            {
                if (exportedKeys.Contains(info.Path ?? info.Name)) continue;
                skipped.Add(new ExportSkip
                {
                    Category = "blocks",
                    Name = info.Name,
                    Reason = "blocks_only_filter",
                    Detail = $"listed as {info.Type}; blocks-only export walks OB/FB/FC/DB",
                });
                listedUnits.Add(new
                {
                    name = info.Name,
                    type = info.Type,
                    status = "skipped",
                    reason = "blocks_only_filter",
                    detail = $"listed as {info.Type}; not in OB/FB/FC/DB export walk",
                    knowHow = info.KnowHowProtected,
                });
            }
            WriteBlocksManifest(root, listed, listedUnits, skipped, exported, failures.Count);
            exportSw.Stop();

            var inconsistent = failures.Any(f =>
                f.IndexOf("Inconsistent", StringComparison.OrdinalIgnoreCase) >= 0 ||
                f.IndexOf("IsConsistent=false", StringComparison.OrdinalIgnoreCase) >= 0);

            var message = failures.Count == 0
                ? $"Exported {exported} blocks to {root}"
                : $"Exported {exported} blocks; {failures.Count} failed (first: {failures[0]})";
            if (!string.IsNullOrWhiteSpace(compileNote))
            {
                message = compileNote + " | " + message;
            }
            message += $" | timings compile={compileMs}ms list={listSw.ElapsedMilliseconds}ms export={exportSw.ElapsedMilliseconds}ms knowHowProtected={knowHowCount}";

            return new ExportBlockResult
            {
                Ok = failures.Count == 0 || exported > 0,
                BlockName = "*",
                BlockType = "ALL",
                ExportPath = root,
                ExportedCount = exported,
                FailedCount = failures.Count,
                CompileMs = compileMs,
                ListMs = listSw.ElapsedMilliseconds,
                ExportMs = exportSw.ElapsedMilliseconds,
                KnowHowProtectedCount = knowHowCount,
                Message = message,
                Error = exported == 0
                    ? new ToolError
                    {
                        Code = failures.Any(f =>
                                   f.IndexOf("license", StringComparison.OrdinalIgnoreCase) >= 0)
                            ? "license_missing"
                            : inconsistent
                                ? "inconsistent_blocks"
                                : "export_failed",
                        Message = failures.FirstOrDefault() ?? "no blocks exported",
                    }
                    : null,
            };
        }
        catch (Exception ex)
        {
            return FailExport("openness_error", Unwrap(ex).Message);
        }
    }

    /// <summary>Public wrapper so full-surface export can compile before walking groups.</summary>

    private IEnumerable<(object Group, string Prefix)> EnumerateBlockRoots()
    {
        var plc = _projects.PlcSoftware;
        if (plc is null) yield break;

        var user = GetProp(plc, "BlockGroup");
        if (user is not null) yield return (user, "");

        var system = OpennessExport.GetFirstProp(plc, "SystemBlockGroup");
        if (system is not null) yield return (system, "System");

        var units = OpennessExport.GetFirstProp(plc, "SoftwareUnitGroup", "SoftwareUnits", "UnitGroup");
        foreach (var unit in OpennessExport.Enumerate(units, "SoftwareUnits", "Units", "Items"))
        {
            var bg = OpennessExport.GetFirstProp(unit, "BlockGroup");
            if (bg is null) continue;
            var uname = OpennessExport.GetPropString(unit, "Name") ?? "Unit";
            yield return (bg, "Units/" + uname);
        }
    }

    private (object? Block, BlockInfo? Info) FindBlockAnywhere(string name, string? typeHint)
    {
        var normalized = name.Replace('\\', '/').Trim();
        var isPath = normalized.Contains('/');
        foreach (var (group, prefix) in EnumerateBlockRoots())
        {
            var found = FindBlock(group, normalized, typeHint, prefix, isPath);
            if (found.Block is not null) return found;
        }
        return (null, null);
    }

    private void CollectBlocks(object group, string relative, List<BlockInfo> sink)
    {
        if (GetProp(group, "Blocks") is IEnumerable blocks)
        {
            foreach (var block in blocks)
            {
                sink.Add(ToBlockInfo(block, relative));
            }
        }

        if (GetProp(group, "Groups") is IEnumerable groups)
        {
            foreach (var child in groups)
            {
                var name = GetPropString(child, "Name") ?? "Group";
                var childRel = string.IsNullOrEmpty(relative) ? name : relative + "/" + name;
                CollectBlocks(child, childRel, sink);
            }
        }
    }

    private (object? Block, BlockInfo? Info) FindBlock(object group, string name, string? typeHint, string relative, bool matchPath = false)
    {
        var hint = NormalizeTypeFilter(typeHint);

        if (GetProp(group, "Blocks") is IEnumerable blocks)
        {
            foreach (var block in blocks)
            {
                var info = ToBlockInfo(block, relative);
                bool match;
                if (matchPath)
                {
                    match = string.Equals(info.Path, name, StringComparison.OrdinalIgnoreCase)
                        || (name.StartsWith("Units/", StringComparison.OrdinalIgnoreCase) && string.Equals(info.Path, name, StringComparison.OrdinalIgnoreCase))
                        || string.Equals(info.Path, "Units/" + name, StringComparison.OrdinalIgnoreCase);
                }
                else
                {
                    match = string.Equals(info.Name, name, StringComparison.OrdinalIgnoreCase);
                }
                if (!match) continue;
                if (hint is not null && !string.Equals(info.Type, hint, StringComparison.OrdinalIgnoreCase)) continue;
                return (block, info);
            }
        }

        if (GetProp(group, "Groups") is IEnumerable groups)
        {
            foreach (var child in groups)
            {
                var childName = GetPropString(child, "Name") ?? "Group";
                var childRel = string.IsNullOrEmpty(relative) ? childName : relative + "/" + childName;
                var found = FindBlock(child, name, typeHint, childRel, matchPath);
                if (found.Block is not null) return found;
            }
        }

        return (null, null);
    }

    private static BlockInfo ToBlockInfo(object block, string relative)
    {
        var name = GetPropString(block, "Name") ?? "Unknown";
        var typeName = block.GetType().Name;
        var mapped = MapBlockType(typeName, name);
        int? number = null;
        var numObj = GetProp(block, "Number");
        if (numObj is int i) number = i;
        else if (numObj is not null && int.TryParse(numObj.ToString(), out var parsed)) number = parsed;

        return new BlockInfo
        {
            Name = name,
            Type = mapped,
            Path = string.IsNullOrEmpty(relative) ? name : relative + "/" + name,
            ProgrammingLanguage = GetPropString(block, "ProgrammingLanguage"),
            Number = number,
            KnowHowProtected = IsKnowHowProtected(block),
        };
    }

    /// <summary>Export order: OB, then FB/FC, then DB. Serial Export stays on one Portal.</summary>

    /// <summary>Export order: OB, then FB/FC, then DB. Serial Export stays on one Portal.</summary>
    public static int ExportRank(string type) => type switch
    {
        "OB" => 0,
        "FB" or "FC" => 1,
        "DB" => 2,
        _ => 3,
    };

    /// <summary>
    /// Best-effort KnowHow / know-how-protection flag via Openness reflection.
    /// Encrypted bodies still get exported (interface + CALLS); Python skips SCL only.
    /// </summary>

    /// <summary>
    /// Best-effort KnowHow / know-how-protection flag via Openness reflection.
    /// Encrypted bodies still get exported (interface + CALLS); Python skips SCL only.
    /// </summary>
    public static bool IsKnowHowProtected(object block)
    {
        foreach (var name in new[] { "IsKnowHowProtected", "KnowHowProtection", "HasKnowHowProtection" })
        {
            var val = GetProp(block, name);
            if (val is null) continue;
            if (val is bool flag) return flag;
            var text = val.ToString() ?? "";
            if (text.Equals("True", StringComparison.OrdinalIgnoreCase)) return true;
            if (text.Equals("False", StringComparison.OrdinalIgnoreCase)) continue;
            if (text.IndexOf("Unprotected", StringComparison.OrdinalIgnoreCase) >= 0) continue;
            if (text.IndexOf("Protected", StringComparison.OrdinalIgnoreCase) >= 0) return true;
            foreach (var nested in new[] { "IsProtected", "Protected", "IsKnowHowProtected" })
            {
                var inner = GetProp(val, nested);
                if (inner is bool innerFlag && innerFlag) return true;
            }
        }
        return false;
    }

    private static void WriteBlocksManifest(
        string root,
        ListBlocksResult listed,
        List<object> units,
        List<ExportSkip> skipped,
        int exported,
        int failed)
    {
        try
        {
            var manifest = new
            {
                ok = exported > 0 || failed == 0,
                mode = "blocks",
                projectName = listed.PlcName,
                counts = new Dictionary<string, ExportCategoryCount>(StringComparer.OrdinalIgnoreCase)
                {
                    ["blocks"] = new ExportCategoryCount
                    {
                        Exported = exported,
                        Failed = failed,
                        Skipped = skipped.Count,
                    },
                },
                skipped,
                listed = units,
                layout = "Blocks/*.xml",
            };
            File.WriteAllText(
                Path.Combine(root, "manifest.json"),
                JsonSerializer.Serialize(manifest, JsonDefaults.Options),
                new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
        }
        catch
        {
            // Manifest is best-effort; journal + Python inventory still record units.
        }
    }

    private static void AppendExportJournal(string journalPath, BlockInfo info, string xmlPath, bool ok, string? error)
    {
        try
        {
            var line = JsonSerializer.Serialize(new
            {
                name = info.Name,
                type = info.Type,
                path = xmlPath,
                ok,
                knowHow = info.KnowHowProtected,
                error,
            });
            using var fs = new FileStream(
                journalPath,
                FileMode.Append,
                FileAccess.Write,
                FileShare.ReadWrite);
            using var writer = new StreamWriter(fs, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
            writer.WriteLine(line);
            writer.Flush();
        }
        catch
        {
            // Journal is best-effort; Python still globs leftover XML after CLI exit.
        }
    }

    public static string MapBlockType(string clrTypeName, string blockName)
    {
        var t = clrTypeName ?? "";
        var upper = t.ToUpperInvariant();

        // net481: string.Contains(value, StringComparison) is unavailable — use IndexOf.
        if (ContainsIgnoreCase(t, "OrganizationBlock") ||
            upper == "OB" ||
            Regex.IsMatch(blockName ?? "", @"^OB\d+", RegexOptions.IgnoreCase))
        {
            return "OB";
        }

        if (ContainsIgnoreCase(t, "FunctionBlock") || upper == "FB")
        {
            return "FB";
        }

        if (upper == "FC" ||
            (ContainsIgnoreCase(t, "Function") && !ContainsIgnoreCase(t, "FunctionBlock")))
        {
            return "FC";
        }

        if (ContainsIgnoreCase(t, "DataBlock") ||
            ContainsIgnoreCase(t, "GlobalDB") ||
            ContainsIgnoreCase(t, "InstanceDB") ||
            ContainsIgnoreCase(t, "ArrayDB") ||
            upper is "DB" or "GLOBALDB" or "INSTANCEDB" or "ARRAYDB")
        {
            return "DB";
        }

        return "OTHER";
    }

    public TagTableDetailsResult GetTagTable(string? tableName = null)
    {
        if (_projects.PlcSoftware is null)
        {
            return new TagTableDetailsResult
            {
                Ok = false,
                Error = new ToolError { Code = "invalid_argument", Message = "No project open. Call tia.open_project first." },
            };
        }

        try
        {
            var tagTableGroup = GetProp(_projects.PlcSoftware, "TagTableGroup");
            if (tagTableGroup is null)
            {
                return new TagTableDetailsResult
                {
                    Ok = false,
                    Error = new ToolError { Code = "dependency_unavailable", Message = "PlcSoftware.TagTableGroup not found." },
                };
            }

            var tables = new List<object>();
            CollectTagTables(tagTableGroup, tables);

            if (tables.Count == 0)
            {
                return new TagTableDetailsResult
                {
                    Ok = true,
                    TableName = tableName,
                    Count = 0,
                    Tags = new List<TagInfo>(),
                    Message = "No tag tables found.",
                };
            }

            object? targetTable = null;
            if (!string.IsNullOrWhiteSpace(tableName))
            {
                targetTable = tables.FirstOrDefault(t =>
                    string.Equals(GetPropString(t, "Name"), tableName.Trim(), StringComparison.OrdinalIgnoreCase));
            }
            targetTable ??= tables[0];

            var actualName = GetPropString(targetTable, "Name") ?? tableName ?? "Default";
            var tagsList = new List<TagInfo>();
            var tagsProp = GetProp(targetTable, "Tags");
            if (tagsProp is IEnumerable tagEnum)
            {
                foreach (var tag in tagEnum)
                {
                    var tName = GetPropString(tag, "Name") ?? "";
                    var dataType = GetPropString(tag, "DataTypeName") ?? GetPropString(tag, "DataType") ?? "";
                    var addr = GetPropString(tag, "LogicalAddress") ?? "";
                    var comment = GetPropString(tag, "Comment");
                    tagsList.Add(new TagInfo
                    {
                        Name = tName,
                        DataType = dataType,
                        LogicalAddress = addr,
                        Comment = comment,
                    });
                }
            }

            return new TagTableDetailsResult
            {
                Ok = true,
                TableName = actualName,
                Count = tagsList.Count,
                Tags = tagsList,
                Message = $"Found {tagsList.Count} tags in '{actualName}'.",
            };
        }
        catch (Exception ex)
        {
            return new TagTableDetailsResult
            {
                Ok = false,
                Error = new ToolError { Code = "openness_error", Message = Unwrap(ex).Message },
            };
        }
    }

    private void CollectTagTables(object group, List<object> sink)
    {
        var tables = GetProp(group, "TagTables");
        if (tables is IEnumerable list)
        {
            foreach (var t in list)
            {
                if (t is not null) sink.Add(t);
            }
        }
        var subGroups = GetProp(group, "Groups");
        if (subGroups is IEnumerable subList)
        {
            foreach (var sg in subList)
            {
                if (sg is not null) CollectTagTables(sg, sink);
            }
        }
    }

    public (bool Ok, object? Unit, string? Error) EnsureSoftwareUnit(
        string unitName,
        string? namespaceName = null,
        IEnumerable<string>? relations = null)
    {
        if (string.IsNullOrWhiteSpace(unitName)) return (false, null, "unitName required");
        var plc = _projects.PlcSoftware;
        if (plc is null) return (false, null, "No project open");

        var existing = FindSoftwareUnit(unitName);
        if (existing is not null) return (true, existing, null);

        var units = OpennessExport.GetFirstProp(plc, "SoftwareUnitGroup", "SoftwareUnits", "UnitGroup");
        if (units is null) return (false, null, "SoftwareUnitGroup not available on this PLC");

        var composition = OpennessExport.GetFirstProp(units, "SoftwareUnits", "Units", "Items") ?? units;
        var createMethod = composition.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
            .FirstOrDefault(m => m.Name == "Create" && (m.GetParameters().Length == 1 || m.GetParameters().Length == 2));

        if (createMethod is null)
        {
            return (false, null, "SoftwareUnits.Create method not found");
        }

        try
        {
            object? created = null;
            if (createMethod.GetParameters().Length == 2 && namespaceName is not null)
            {
                created = createMethod.Invoke(composition, new object[] { unitName.Trim(), namespaceName.Trim() });
            }
            else
            {
                created = createMethod.Invoke(composition, new object[] { unitName.Trim() });
                if (namespaceName is not null && created is not null)
                {
                    var nsProp = created.GetType().GetProperty("Namespace");
                    if (nsProp is not null && nsProp.CanWrite)
                    {
                        nsProp.SetValue(created, namespaceName.Trim());
                    }
                }
            }

            if (relations is not null && created is not null)
            {
                var relGroup = OpennessExport.GetFirstProp(created, "RelationGroup", "Relations");
                if (relGroup is not null)
                {
                    var relComp = OpennessExport.GetFirstProp(relGroup, "Relations", "Items") ?? relGroup;
                    var relCreate = relComp.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
                        .FirstOrDefault(m => m.Name == "Create" && m.GetParameters().Length == 1);
                    if (relCreate is not null)
                    {
                        foreach (var relName in relations)
                        {
                            var targetUnit = FindSoftwareUnit(relName);
                            if (targetUnit is not null)
                            {
                                try
                                {
                                    if (relCreate.GetParameters()[0].ParameterType == typeof(string))
                                    {
                                        relCreate.Invoke(relComp, new object[] { relName });
                                    }
                                    else
                                    {
                                        relCreate.Invoke(relComp, new object[] { targetUnit });
                                    }
                                }
                                catch
                                {
                                    // best effort for relation creation
                                }
                            }
                        }
                    }
                }
            }

            return (true, created, null);
        }
        catch (Exception ex)
        {
            return (false, null, Unwrap(ex).Message);
        }
    }

    /// <summary>
    /// Delete each named block wherever it lives in the PLC. The offline project build calls this
    /// on a project it has just created: <c>ImportOptions.Override</c> only replaces a same-name
    /// block inside the target group, so a factory default such as OB1 "Main" in the root group
    /// makes TIA reject an OB of that name which is imported straight into its own group.
    /// </summary>
    public (bool Ok, List<string> Removed, string? Error) DeleteBlocksAnywhere(IEnumerable<string> names)
    {
        var removed = new List<string>();
        if (_projects.PlcSoftware is null)
        {
            return (false, removed, "No project open. Call tia.open_project first.");
        }

        try
        {
            foreach (var raw in names)
            {
                var name = raw.Trim();
                if (name.Length == 0)
                {
                    continue;
                }
                var (block, _) = FindBlockAnywhere(name, null);
                if (block is null)
                {
                    continue;
                }
                var (deleted, skip, _) = OpennessMutate.TryDelete(block);
                if (!deleted)
                {
                    return (false, removed, $"Failed to delete existing block '{name}': {skip}");
                }
                removed.Add(name);
            }
            return (true, removed, null);
        }
        catch (Exception ex)
        {
            return (false, removed, Unwrap(ex).Message);
        }
    }

    public (bool Ok, string? Error) MoveBlockToGroup(string blockName, string groupPath)
    {
        var (block, info) = FindBlockAnywhere(blockName, null);
        if (block is null) return (false, $"Block '{blockName}' not found.");

        var targetGroup = FindOrCreateBlockGroup(groupPath);
        if (targetGroup is null) return (false, $"Failed to find or create target group '{groupPath}'.");

        var tempXml = Path.Combine(Path.GetTempPath(), $"move_{Guid.NewGuid():N}_{blockName}.xml");
        try
        {
            var exportRes = ExportBlock(blockName, tempXml);
            if (!exportRes.Ok) return (false, exportRes.Error?.Message ?? "Export failed before move.");

            var (deleted, skip, api) = OpennessMutate.TryDelete(block);
            if (!deleted) return (false, $"Failed to delete block '{blockName}' from previous group: {skip}");

            var targetBlocks = GetProp(targetGroup, "Blocks");
            if (targetBlocks is null) return (false, "Target group has no Blocks composition.");

            return ImportBlockToComposition(targetBlocks, tempXml, overwrite: true);
        }
        finally
        {
            if (File.Exists(tempXml)) try { File.Delete(tempXml); } catch { }
        }
    }

    private (bool Ok, string? Error) ImportBlockToComposition(object blocks, string xmlPath, bool overwrite)
    {
        var import = blocks.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
            .FirstOrDefault(m =>
            {
                if (m.Name != "Import") return false;
                var ps = m.GetParameters();
                return ps.Length == 2 &&
                       ps[0].ParameterType.Name.IndexOf("FileInfo", StringComparison.Ordinal) >= 0 &&
                       ps[1].ParameterType.Name.IndexOf("ImportOptions", StringComparison.Ordinal) >= 0;
            });
        if (import is null) return (false, "Blocks.Import not found on target group.");

        var fileInfoType = import.GetParameters()[0].ParameterType;
        var importOptionsType = import.GetParameters()[1].ParameterType;
        object importOption = Enum.Parse(importOptionsType, overwrite ? "Override" : "None");
        var fileInfo = Activator.CreateInstance(fileInfoType, xmlPath)!;
        import.Invoke(blocks, new[] { fileInfo, importOption });
        return (true, null);
    }
}
