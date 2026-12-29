using System.Collections;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>Lists and exports PLC blocks (OB / FB / FC / DB) via Openness.</summary>

/// <summary>Block import, external SCL source generation, and folder management.</summary>
public sealed partial class BlockService
{
    /// <summary>
    /// Import a SimaticML block XML via BlockGroup.Blocks.Import(FileInfo, ImportOptions).
    /// Does not save the project — call ProjectService.SaveProject afterwards.
    /// </summary>
    public ImportBlockResult ImportBlock(string xmlPath, bool overwrite = true, string? softwareUnit = null)
    {
        if (string.IsNullOrWhiteSpace(xmlPath))
        {
            return FailImport("invalid_argument", "xml_path is required.");
        }

        if (_projects.PlcSoftware is null)
        {
            return FailImport("invalid_argument", "No project open. Call tia.open_project first.");
        }

        var full = Path.GetFullPath(xmlPath);
        if (!File.Exists(full))
        {
            return FailImport("not_found", $"XML file not found: {full}");
        }

        try
        {
            object? blockGroup = null;
            if (!string.IsNullOrWhiteSpace(softwareUnit))
            {
                var unit = FindSoftwareUnit(softwareUnit);
                if (unit is not null)
                {
                    blockGroup = GetProp(unit, "BlockGroup");
                }
                if (blockGroup is null)
                {
                    blockGroup = FindOrCreateBlockGroup(softwareUnit);
                }
                if (blockGroup is null)
                {
                    return FailImport("not_found", $"Target block group or software unit '{softwareUnit}' could not be resolved or created.");
                }
            }
            else
            {
                blockGroup = GetProp(_projects.PlcSoftware, "BlockGroup")
                    ?? throw new InvalidOperationException("PlcSoftware.BlockGroup is null.");
            }
            var blocks = GetProp(blockGroup, "Blocks")
                ?? throw new InvalidOperationException("BlockGroup.Blocks is null.");

            var import = blocks.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
                .FirstOrDefault(m =>
                {
                    if (m.Name != "Import") return false;
                    var ps = m.GetParameters();
                    return ps.Length == 2 &&
                           ps[0].ParameterType.Name.IndexOf("FileInfo", StringComparison.Ordinal) >= 0 &&
                           ps[1].ParameterType.Name.IndexOf("ImportOptions", StringComparison.Ordinal) >= 0;
                });

            if (import is null)
            {
                return FailImport(
                    "dependency_unavailable",
                    "Blocks.Import(FileInfo, ImportOptions) not found.");
            }

            var fileInfoType = import.GetParameters()[0].ParameterType;
            var importOptionsType = import.GetParameters()[1].ParameterType;
            var optionName = overwrite ? "Override" : "None";
            object importOption;
            try
            {
                importOption = Enum.Parse(importOptionsType, optionName);
            }
            catch (ArgumentException)
            {
                // Some Openness builds use Overwrite instead of Override.
                if (overwrite)
                {
                    try
                    {
                        importOption = Enum.Parse(importOptionsType, "Overwrite");
                        optionName = "Overwrite";
                    }
                    catch (ArgumentException)
                    {
                        return FailImport(
                            "dependency_unavailable",
                            $"ImportOptions.{optionName} not found on Openness API.");
                    }
                }
                else
                {
                    return FailImport(
                        "dependency_unavailable",
                        $"ImportOptions.{optionName} not found on Openness API.");
                }
            }

            if (XmlLooksLikeSafety(full))
            {
                return FailImport(
                    "safety_block",
                    "Refusing Blocks.Import for Safety/F-block XML. Never write F-block bodies.");
            }

            var fileInfo = Activator.CreateInstance(fileInfoType, full)!;
            var imported = import.Invoke(blocks, new[] { fileInfo, importOption });
            var names = ExtractImportedNames(imported);
            if (names.Any(LooksLikeSafetyName))
            {
                return FailImport(
                    "safety_block",
                    "Refusing Blocks.Import: imported name looks like a Safety/F-block. Never write F-block bodies.");
            }

            return new ImportBlockResult
            {
                Ok = true,
                XmlPath = full,
                Overwrite = overwrite,
                Kind = "block",
                ImportedNames = names,
                Api = $"BlockGroup.Blocks.Import(FileInfo, ImportOptions.{optionName})",
                Message = names.Count == 0
                    ? $"Imported from {Path.GetFileName(full)} (ImportOptions.{optionName})."
                    : $"Imported {names.Count} item(s): {string.Join(", ", names)}.",
            };
        }
        catch (Exception ex)
        {
            return FailImport("openness_error", Unwrap(ex).Message);
        }
    }

    /// <summary>
    /// Import SimaticML / AML / HMI XML into the matching Openness composition
    /// when that composition actually exposes <c>Import</c>. Missing members
    /// fail closed with <c>no_import</c> — never invent an API.
    /// </summary>

    /// <summary>
    /// Import SimaticML / AML / HMI XML into the matching Openness composition
    /// when that composition actually exposes <c>Import</c>. Missing members
    /// fail closed with <c>no_import</c> — never invent an API.
    /// </summary>
    public ImportBlockResult ImportXml(string xmlPath, bool overwrite = true, string? kindHint = null, string? softwareUnit = null)
    {
        if (string.IsNullOrWhiteSpace(xmlPath))
        {
            return FailImport("invalid_argument", "xml_path is required.");
        }

        var full = Path.GetFullPath(xmlPath);
        if (!File.Exists(full))
        {
            return FailImport("not_found", $"XML file not found: {full}");
        }

        string head;
        try
        {
            head = File.ReadAllText(full);
        }
        catch (Exception ex)
        {
            return FailImport("openness_error", Unwrap(ex).Message);
        }

        var kind = string.IsNullOrWhiteSpace(kindHint) || kindHint == "auto"
            ? OpennessMutate.ClassifyXmlKind(head, Path.GetFileName(full))
            : kindHint!.Trim().ToLowerInvariant();

        if (kind is "block" or "type" or "cfc" or "to")
        {
            if (XmlLooksLikeSafety(full))
            {
                return FailImport(
                    "safety_block",
                    "Refusing Import for Safety/F-block XML. Never write F-block bodies.");
            }
        }

        if (_projects.PlcSoftware is null && kind is not "hmi" and not "hardware")
        {
            return FailImport("invalid_argument", "No project open. Call tia.open_project first.");
        }

        if (kind == "block")
        {
            return ImportBlock(full, overwrite, softwareUnit);
        }

        try
        {
            var resolved = ResolveImportComposition(kind, head, softwareUnit);
            if (resolved.SkipReason is not null)
            {
                return new ImportBlockResult
                {
                    Ok = false,
                    XmlPath = full,
                    Overwrite = overwrite,
                    Kind = kind,
                    SkipReason = resolved.SkipReason,
                    Api = resolved.Api,
                    Error = new ToolError
                    {
                        Code = resolved.SkipReason == "no_import" ? "dependency_unavailable" : "openness_error",
                        Message = resolved.Detail ?? resolved.Api ?? "Import composition not found.",
                    },
                };
            }

            var imported = OpennessMutate.TryImport(resolved.Composition!, full, overwrite);
            if (imported.SkipReason is not null)
            {
                return new ImportBlockResult
                {
                    Ok = false,
                    XmlPath = full,
                    Overwrite = overwrite,
                    Kind = kind,
                    SkipReason = imported.SkipReason,
                    Api = imported.Api,
                    Error = new ToolError
                    {
                        Code = imported.SkipReason == "no_import" ? "dependency_unavailable" : "openness_error",
                        Message = imported.Api + " — " + imported.SkipReason,
                    },
                };
            }

            var names = OpennessMutate.ExtractNames(imported.Imported);
            if (names.Any(LooksLikeSafetyName))
            {
                return FailImport(
                    "safety_block",
                    "Refusing Import: imported name looks like a Safety/F-block. Never write F-block bodies.");
            }

            return new ImportBlockResult
            {
                Ok = true,
                XmlPath = full,
                Overwrite = overwrite,
                Kind = kind,
                ImportedNames = names,
                Api = imported.Api,
                Message = names.Count == 0
                    ? $"Imported {kind} from {Path.GetFileName(full)} via {imported.Api}."
                    : $"Imported {names.Count} {kind} item(s): {string.Join(", ", names)}.",
            };
        }
        catch (Exception ex)
        {
            return FailImport("openness_error", Unwrap(ex).Message);
        }
    }

    /// <summary>
    /// Official reverse of GenerateBlocksFromSource (Openness 5.11.3.18):
    /// <c>PlcBlock.GenerateSourceFromBlocks(FileInfo)</c> for writable non-safety blocks.
    /// </summary>

    /// <summary>
    /// Official reverse of GenerateBlocksFromSource (Openness 5.11.3.18):
    /// <c>PlcBlock.GenerateSourceFromBlocks(FileInfo)</c> for writable non-safety blocks.
    /// </summary>
    public GenerateSourceFromBlockResult GenerateSourceFromBlock(
        string blockName,
        string? sourcePath = null,
        string? typeHint = null)
    {
        if (string.IsNullOrWhiteSpace(blockName))
        {
            return FailGenerateSource("invalid_argument", "block_name is required.");
        }

        if (LooksLikeSafetyName(blockName) || LooksLikeSafetyLanguage(typeHint))
        {
            return FailGenerateSource(
                "safety_block",
                "Refusing GenerateSourceFromBlocks for Safety/F-block. Never write F-block bodies.");
        }

        if (_projects.PlcSoftware is null)
        {
            return FailGenerateSource("invalid_argument", "No project open. Call tia.open_project first.");
        }

        try
        {
            var match = FindBlockAnywhere(blockName.Trim(), typeHint);
            if (match.Block is null)
            {
                return FailGenerateSource("not_found", $"Block '{blockName}' not found.");
            }

            if (LooksLikeSafetyLanguage(match.Info?.ProgrammingLanguage) || LooksLikeSafetyName(match.Info?.Name))
            {
                return FailGenerateSource(
                    "safety_block",
                    "Refusing GenerateSourceFromBlocks for Safety/F-block. Never write F-block bodies.");
            }

            var outPath = string.IsNullOrWhiteSpace(sourcePath)
                ? Path.Combine(Path.GetTempPath(), "researchos-tia-source", Sanitize(blockName) + ".scl")
                : Path.GetFullPath(sourcePath);

            var generated = OpennessMutate.TryGenerateSourceFromBlocks(match.Block, outPath);
            if (generated.SkipReason is not null)
            {
                return new GenerateSourceFromBlockResult
                {
                    Ok = false,
                    BlockName = match.Info?.Name ?? blockName,
                    SourcePath = outPath,
                    Api = generated.Api,
                    Error = new ToolError
                    {
                        Code = generated.SkipReason is "no_export" or "no_import"
                            ? "dependency_unavailable"
                            : generated.SkipReason == "know_how"
                                ? "know_how"
                                : "openness_error",
                        Message = generated.Api + " — " + generated.SkipReason,
                    },
                };
            }

            return new GenerateSourceFromBlockResult
            {
                Ok = true,
                BlockName = match.Info?.Name ?? blockName,
                SourcePath = outPath,
                Api = generated.Api,
                Message = $"Generated source from {match.Info?.Name ?? blockName} via {generated.Api}.",
            };
        }
        catch (Exception ex)
        {
            return FailGenerateSource("openness_error", Unwrap(ex).Message);
        }
    }

    /// <summary>
    /// Create a technology object only when <c>TechnologicalObjectGroup.Create</c> exists.
    /// </summary>

    /// <summary>
    /// Create a technology object only when <c>TechnologicalObjectGroup.Create</c> exists.
    /// </summary>
    public ImportBlockResult CreateTechnologicalObject(string name, string? typeIdentifier)
    {
        if (string.IsNullOrWhiteSpace(name))
        {
            return FailImport("invalid_argument", "name is required.");
        }
        if (_projects.PlcSoftware is null)
        {
            return FailImport("invalid_argument", "No project open. Call tia.open_project first.");
        }

        var group = OpennessExport.GetFirstProp(
            _projects.PlcSoftware, "TechnologicalObjectGroup", "TechnologyObjectGroup", "TechnologicalObjects");
        if (group is null)
        {
            return new ImportBlockResult
            {
                Ok = false,
                Kind = "to",
                SkipReason = "no_import",
                Api = "TechnologicalObjectGroup.Create",
                Error = new ToolError
                {
                    Code = "dependency_unavailable",
                    Message = "TechnologicalObjectGroup not present on this Openness build.",
                },
            };
        }

        var created = OpennessMutate.TryCreateOn(group, name.Trim(), typeIdentifier);
        if (created.SkipReason is not null)
        {
            return new ImportBlockResult
            {
                Ok = false,
                Kind = "to",
                SkipReason = created.SkipReason,
                Api = created.Api,
                Error = new ToolError { Code = "dependency_unavailable", Message = created.Api },
            };
        }

        var createdName = OpennessExport.GetPropString(created.Created, "Name") ?? name;
        return new ImportBlockResult
        {
            Ok = true,
            Kind = "to",
            Api = created.Api,
            ImportedNames = new List<string> { createdName },
            Message = $"Created technology object {createdName} via {created.Api}.",
        };
    }

    /// <summary>Delete a technology object only when <c>Delete()</c> exists on the instance.</summary>

    /// <summary>Delete a technology object only when <c>Delete()</c> exists on the instance.</summary>
    public ImportBlockResult DeleteTechnologicalObject(string name)
    {
        if (string.IsNullOrWhiteSpace(name))
        {
            return FailImport("invalid_argument", "name is required.");
        }
        if (_projects.PlcSoftware is null)
        {
            return FailImport("invalid_argument", "No project open. Call tia.open_project first.");
        }

        var group = OpennessExport.GetFirstProp(
            _projects.PlcSoftware, "TechnologicalObjectGroup", "TechnologyObjectGroup", "TechnologicalObjects");
        if (group is null)
        {
            return new ImportBlockResult
            {
                Ok = false,
                Kind = "to",
                SkipReason = "no_import",
                Api = "TechnologicalObject.Delete",
                Error = new ToolError
                {
                    Code = "dependency_unavailable",
                    Message = "TechnologicalObjectGroup not present on this Openness build.",
                },
            };
        }

        object? match = null;
        foreach (var item in OpennessExport.WalkGroups(group, new[] { "TechnologicalObjects", "TechnologyObjects", "Objects" }))
        {
            if (string.Equals(OpennessExport.GetPropString(item.Item, "Name"), name.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                match = item.Item;
                break;
            }
        }
        if (match is null)
        {
            return FailImport("not_found", $"Technology object '{name}' not found.");
        }

        var deleted = OpennessMutate.TryDelete(match);
        if (deleted.SkipReason is not null)
        {
            return new ImportBlockResult
            {
                Ok = false,
                Kind = "to",
                SkipReason = deleted.SkipReason,
                Api = deleted.Api,
                Error = new ToolError { Code = "dependency_unavailable", Message = deleted.Api },
            };
        }

        return new ImportBlockResult
        {
            Ok = true,
            Kind = "to",
            Api = deleted.Api,
            ImportedNames = new List<string> { name.Trim() },
            Message = $"Deleted technology object {name} via {deleted.Api}.",
        };
    }

    /// <summary>
    /// Import SCL via the official Openness External Source path:
    /// <c>PlcSoftware.ExternalSourceGroup.ExternalSources.CreateFromFile(name, path)</c>
    /// then <c>PlcExternalSource.GenerateBlocksFromSource()</c>.
    ///
    /// Verified against Siemens TIA Portal Openness docs
    /// ("Generating blocks from source" / "Adding external sources"):
    /// existing generated blocks are overwritten; an exception rolls the project back.
    /// Assumed (reflection, same pattern as Import): CreateFromFile(string, string),
    /// optional Find/Delete of a same-named external source, and a parameterless
    /// GenerateBlocksFromSource() (GenerateBlockOption.None if the overload exists).
    /// Does not save the project — call ProjectService.SaveProject afterwards.
    /// </summary>

    /// <summary>
    /// Import SCL via the official Openness External Source path:
    /// <c>PlcSoftware.ExternalSourceGroup.ExternalSources.CreateFromFile(name, path)</c>
    /// then <c>PlcExternalSource.GenerateBlocksFromSource()</c>.
    ///
    /// Verified against Siemens TIA Portal Openness docs
    /// ("Generating blocks from source" / "Adding external sources"):
    /// existing generated blocks are overwritten; an exception rolls the project back.
    /// Assumed (reflection, same pattern as Import): CreateFromFile(string, string),
    /// optional Find/Delete of a same-named external source, and a parameterless
    /// GenerateBlocksFromSource() (GenerateBlockOption.None if the overload exists).
    /// Does not save the project — call ProjectService.SaveProject afterwards.
    /// </summary>
    public GenerateFromSourceResult GenerateBlocksFromSource(string sclPath, bool overwrite = true, string? softwareUnit = null)
    {
        if (string.IsNullOrWhiteSpace(sclPath))
        {
            return FailGenerate("invalid_argument", "scl_path is required.");
        }

        var full = Path.GetFullPath(sclPath);
        if (!File.Exists(full))
        {
            return FailGenerate("not_found", $"SCL file not found: {full}");
        }

        string sclText;
        try
        {
            sclText = File.ReadAllText(full);
        }
        catch (Exception ex)
        {
            return FailGenerate("openness_error", Unwrap(ex).Message);
        }

        if (SclLooksLikeSafety(sclText))
        {
            return FailGenerate(
                "safety_block",
                "Refusing GenerateBlocksFromSource for Safety/F-block SCL. Never write F-block bodies.");
        }

        if (_projects.PlcSoftware is null)
        {
            return FailGenerate("invalid_argument", "No project open. Call tia.open_project first.");
        }

        try
        {
            object? extGroup = null;
            string? unitNote = null;
            if (!string.IsNullOrWhiteSpace(softwareUnit))
            {
                // 优先落位到软件单元;不存在则 EnsureSoftwareUnit(find-or-create)。
                // S7-1200 等经典 CPU 无 SoftwareUnitGroup(软件单元是 S7-1500 特性,
                // EnsureSoftwareUnit 会失败)——此时回退 PLC 根目录放置:块名已全局
                // 唯一,根目录合法落位(与旧构建行为一致),成功消息如实备注。
                var unit = FindSoftwareUnit(softwareUnit);
                if (unit is null)
                {
                    var ensured = EnsureSoftwareUnit(softwareUnit);
                    if (ensured.Ok && ensured.Unit is not null)
                    {
                        unit = ensured.Unit;
                    }
                }
                if (unit is not null)
                {
                    extGroup = GetProp(unit, "ExternalSourceGroup") ?? GetProp(unit, "ExternalSources");
                }
                if (extGroup is null)
                {
                    unitNote = $"software unit '{softwareUnit}' unavailable on this PLC; generated at PLC root";
                    extGroup = GetProp(_projects.PlcSoftware, "ExternalSourceGroup");
                }
            }
            else
            {
                extGroup = GetProp(_projects.PlcSoftware, "ExternalSourceGroup");
            }
            if (extGroup is null)
            {
                return FailGenerate(
                    "dependency_unavailable",
                    "PlcSoftware.ExternalSourceGroup not found. Official Openness path is " +
                    "ExternalSourceGroup.ExternalSources.CreateFromFile + GenerateBlocksFromSource " +
                    "(Siemens TIA Portal Openness API, Generating blocks from source). " +
                    "This TIA/Openness build does not expose it. Linux Docker cannot import SCL.");
            }

            var sources = GetProp(extGroup, "ExternalSources");
            if (sources is null)
            {
                return FailGenerate(
                    "dependency_unavailable",
                    "ExternalSourceGroup.ExternalSources not found on this Openness build.");
            }

            var sourceName = Path.GetFileName(full);
            if (overwrite)
            {
                TryDeleteExternalSource(sources, sourceName);
            }

            var created = TryCreateExternalSource(sources, sourceName, full);
            if (created.Error is not null)
            {
                return created.Error;
            }

            var generated = InvokeGenerateBlocksFromSource(created.Source!);
            if (generated.Error is not null)
            {
                return generated.Error;
            }

            var names = generated.Names ?? new List<string>();
            if (names.Any(LooksLikeSafetyName))
            {
                return FailGenerate(
                    "safety_block",
                    "Refusing result: generated name looks like a Safety/F-block. Never write F-block bodies.");
            }

            return new GenerateFromSourceResult
            {
                Ok = true,
                SclPath = full,
                SourceName = sourceName,
                Overwrite = overwrite,
                GeneratedNames = names,
                Api = "ExternalSourceGroup.ExternalSources.CreateFromFile + GenerateBlocksFromSource",
                Message = (names.Count == 0
                    ? $"Generated blocks from {sourceName} (GenerateBlocksFromSource)."
                    : $"Generated {names.Count} item(s) from {sourceName}: {string.Join(", ", names)}.")
                    + (unitNote is null ? "" : $" ({unitNote})"),
            };
        }
        catch (Exception ex)
        {
            return FailGenerateEx("openness_error", ex);
        }
    }

    /// <summary>Export all OB/FB/FC/DB blocks under exportDir/Blocks (and nested groups).</summary>

    private readonly record struct ImportTarget(object? Composition, string? SkipReason, string? Api, string? Detail);

    private ImportTarget ResolveImportComposition(string kind, string head, string? softwareUnit = null)
    {
        var plc = _projects.PlcSoftware;
        object? unit = null;
        if (!string.IsNullOrWhiteSpace(softwareUnit))
        {
            unit = FindSoftwareUnit(softwareUnit);
        }
        var root = unit ?? plc;
        switch (kind)
        {
            case "type":
            case "types":
            case "udt":
                return CompositionImport(
                    OpennessExport.GetFirstProp(root, "TypeGroup"),
                    "TypeGroup.Types",
                    "Types", "PlcTypes", "DataTypes");
            case "tag":
            case "tags":
                return CompositionImport(
                    OpennessExport.GetFirstProp(root, "TagTableGroup"),
                    "TagTableGroup.TagTables",
                    "TagTables", "ConstantTables");
            case "watch":
                return CompositionImport(
                    OpennessExport.GetFirstProp(plc, "WatchAndForceTableGroup", "WatchAndForceTableSystemGroup", "PlcWatchAndForceTableGroup"),
                    "WatchAndForceTableGroup.WatchTables",
                    "WatchTables", "PlcWatchTables");
            case "force":
                return CompositionImport(
                    OpennessExport.GetFirstProp(plc, "WatchAndForceTableGroup", "WatchAndForceTableSystemGroup", "PlcWatchAndForceTableGroup"),
                    "WatchAndForceTableGroup.ForceTables",
                    "ForceTables", "PlcForceTables");
            case "cfc":
                return CompositionImport(
                    OpennessExport.GetFirstProp(plc, "ChartFolder", "CfcChartFolder", "Charts"),
                    "ChartFolder.Charts",
                    "Charts", "Blocks");
            case "to":
                return CompositionImport(
                    OpennessExport.GetFirstProp(plc, "TechnologicalObjectGroup", "TechnologyObjectGroup", "TechnologicalObjects"),
                    "TechnologicalObjectGroup",
                    "TechnologicalObjects", "TechnologyObjects", "Objects");
            case "hmi":
                return ResolveHmiImport(head);
            case "hardware":
            case "aml":
                return ResolveCaxImport();
            default:
                return new ImportTarget(null, "no_import", OpennessMutate.ApiImport, $"Unknown import kind '{kind}'.");
        }
    }

    private ImportTarget CompositionImport(object? group, string api, params string[] itemProps)
    {
        if (group is null)
        {
            return new ImportTarget(null, "no_import", api, api + " not present on this Openness build.");
        }

        foreach (var prop in itemProps)
        {
            var composition = OpennessExport.GetProp(group, prop);
            if (composition is null) continue;
            if (OpennessMutate.HasImport(composition))
            {
                return new ImportTarget(composition, null, $"{api}.{prop}.Import", null);
            }
        }

        if (OpennessMutate.HasImport(group))
        {
            return new ImportTarget(group, null, api + ".Import", null);
        }

        return new ImportTarget(
            null,
            "no_import",
            api,
            api + " exists but Import(FileInfo, ImportOptions) is not on this type.");
    }

    private ImportTarget ResolveHmiImport(string head)
    {
        foreach (var (kind, _, _, software, _) in _projects.EnumerateSoftware())
        {
            if (kind is not "hmi" and not "hmi_unified") continue;
            string[] folders;
            if (ContainsIgnoreCase(head, "Tag"))
                folders = new[] { "TagFolder", "TagTableFolder" };
            else if (ContainsIgnoreCase(head, "Script") || ContainsIgnoreCase(head, "VBScript"))
                folders = new[] { "VBScriptFolder", "ScriptFolder" };
            else if (ContainsIgnoreCase(head, "TextList"))
                folders = new[] { "TextListFolder" };
            else if (ContainsIgnoreCase(head, "GraphicList"))
                folders = new[] { "GraphicListFolder" };
            else if (ContainsIgnoreCase(head, "Connection"))
                folders = new[] { "ConnectionsFolder", "Connections" };
            else if (ContainsIgnoreCase(head, "Cycle"))
                folders = new[] { "CycleFolder", "CyclesFolder" };
            else
                folders = new[] { "ScreenFolder", "TemplateFolder", "PopupScreenFolder" };

            foreach (var folderName in folders)
            {
                var folder = OpennessExport.GetProp(software, folderName);
                if (folder is null) continue;
                var target = CompositionImport(folder, "Hmi." + folderName, "Screens", "Templates", "TagTables", "Tags", "VBScripts", "Scripts", "TextLists", "GraphicLists", "Connections", "Cycles", "Items");
                if (target.SkipReason is null) return target;
                if (OpennessMutate.HasImport(folder))
                    return new ImportTarget(folder, null, "Hmi." + folderName + ".Import", null);
            }
        }

        return new ImportTarget(
            null,
            "no_import",
            "Hmi.*.Import",
            "HMI Import is not present on this Openness build (HmiTarget folders lack Import).");
    }

    private ImportTarget ResolveCaxImport()
    {
        var project = _projects.Project;
        if (project is null)
        {
            return new ImportTarget(null, "no_import", OpennessMutate.ApiCaxImport, "No project open.");
        }

        object? cax = null;
        try
        {
            cax = _projects.Connection.GetService(project, "Siemens.Engineering.CAx.CAxProvider")
                  ?? OpennessExport.GetProp(project, "CAx");
        }
        catch
        {
            cax = null;
        }

        if (cax is null)
        {
            return new ImportTarget(null, "no_import", OpennessMutate.ApiCaxImport, "CAxProvider not present on this Openness build.");
        }

        if (!OpennessMutate.HasImport(cax) && OpennessMutate.FindMethod(cax, "Import") is null)
        {
            return new ImportTarget(null, "no_import", OpennessMutate.ApiCaxImport, "CAxProvider.Import not found.");
        }

        return new ImportTarget(cax, null, OpennessMutate.ApiCaxImport, null);
    }

    private readonly record struct CreatedSource(object? Source, GenerateFromSourceResult? Error);

    private readonly record struct GeneratedBlocks(List<string>? Names, GenerateFromSourceResult? Error);

    private static void TryDeleteExternalSource(object sources, string sourceName)
    {
        try
        {
            var find = sources.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
                .FirstOrDefault(m =>
                    m.Name == "Find" &&
                    m.GetParameters().Length == 1 &&
                    m.GetParameters()[0].ParameterType == typeof(string));
            if (find is null) return;
            var existing = find.Invoke(sources, new object[] { sourceName });
            if (existing is null) return;
            var delete = existing.GetType().GetMethod("Delete", Type.EmptyTypes);
            delete?.Invoke(existing, null);
        }
        catch
        {
            // Overwrite is best-effort; CreateFromFile may still replace.
        }
    }

    private static CreatedSource TryCreateExternalSource(object sources, string sourceName, string fullPath)
    {
        var create = sources.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
            .FirstOrDefault(m =>
            {
                if (m.Name != "CreateFromFile") return false;
                var ps = m.GetParameters();
                return ps.Length == 2 && ps[0].ParameterType == typeof(string);
            });
        if (create is null)
        {
            return new CreatedSource(
                null,
                FailGenerate(
                    "dependency_unavailable",
                    "ExternalSources.CreateFromFile(string, path) not found. " +
                    "Official Openness API (Adding external sources) is unavailable on this build."));
        }

        var second = create.GetParameters()[1].ParameterType;
        object? secondArg = fullPath;
        if (second.Name.IndexOf("FileInfo", StringComparison.Ordinal) >= 0)
        {
            secondArg = Activator.CreateInstance(second, fullPath);
        }

        var source = create.Invoke(sources, new[] { sourceName, secondArg });
        if (source is null)
        {
            return new CreatedSource(
                null,
                FailGenerate("openness_error", "CreateFromFile returned null."));
        }
        return new CreatedSource(source, null);
    }

    private static GeneratedBlocks InvokeGenerateBlocksFromSource(object source)
    {
        var methods = source.GetType().GetMethods(BindingFlags.Public | BindingFlags.Instance)
            .Where(m => m.Name == "GenerateBlocksFromSource")
            .ToList();
        if (methods.Count == 0)
        {
            return new GeneratedBlocks(
                null,
                FailGenerate(
                    "dependency_unavailable",
                    "PlcExternalSource.GenerateBlocksFromSource() not found. " +
                    "Official Openness API (Generating blocks from source) is unavailable on this build."));
        }

        var parameterless = methods.FirstOrDefault(m => m.GetParameters().Length == 0);
        object? generated;
        if (parameterless is not null)
        {
            generated = parameterless.Invoke(source, null);
        }
        else
        {
            var withOption = methods.FirstOrDefault(m => m.GetParameters().Length == 1);
            if (withOption is null)
            {
                return new GeneratedBlocks(
                    null,
                    FailGenerate(
                        "dependency_unavailable",
                        "GenerateBlocksFromSource overload not usable on this Openness build."));
            }
            var optType = withOption.GetParameters()[0].ParameterType;
            object? option = null;
            try
            {
                option = Enum.Parse(optType, "None");
            }
            catch (ArgumentException)
            {
                return new GeneratedBlocks(
                    null,
                    FailGenerate(
                        "dependency_unavailable",
                        "GenerateBlockOption.None not found on this Openness build."));
            }
            generated = withOption.Invoke(source, new[] { option });
        }

        return new GeneratedBlocks(ExtractImportedNames(generated), null);
    }

    public object? FindSoftwareUnit(string unitName)
    {
        var plc = _projects.PlcSoftware;
        if (plc is null) return null;
        var units = OpennessExport.GetFirstProp(plc, "SoftwareUnitGroup", "SoftwareUnits", "UnitGroup");
        if (units is null) return null;
        foreach (var u in OpennessExport.Enumerate(units, "SoftwareUnits", "Units", "Items"))
        {
            var uname = OpennessExport.GetPropString(u, "Name");
            if (string.Equals(uname, unitName.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                return u;
            }
        }
        return null;
    }

    public object? FindOrCreateBlockGroup(string groupPath)
    {
        var plc = _projects.PlcSoftware;
        if (plc is null) return null;
        var rootGroup = GetProp(plc, "BlockGroup");
        if (rootGroup is null) return null;
        if (string.IsNullOrWhiteSpace(groupPath)) return rootGroup;

        var parts = groupPath.Replace('\\', '/').Split(new[] { '/' }, StringSplitOptions.RemoveEmptyEntries);
        object currentGroup = rootGroup;
        foreach (var part in parts)
        {
            var groups = GetProp(currentGroup, "Groups");
            if (groups is null) return null;

            object? match = null;
            if (groups is System.Collections.IEnumerable list)
            {
                foreach (var item in list)
                {
                    if (item is not null && string.Equals(GetPropString(item, "Name"), part.Trim(), StringComparison.OrdinalIgnoreCase))
                    {
                        match = item;
                        break;
                    }
                }
            }
            if (match is null)
            {
                var (created, skip, api) = OpennessMutate.TryCreateOn(groups, part.Trim(), null);
                if (created is not null)
                {
                    match = created;
                }
            }
            if (match is null) return null;
            currentGroup = match;
        }
        return currentGroup;
    }

    /// <summary>
    /// Delete each named block wherever it lives in the PLC. The offline project build calls this
    /// on a project it has just created: <c>ImportOptions.Override</c> only replaces a same-name
    /// block inside the target group, so a factory default such as OB1 "Main" in the root group
    /// makes TIA reject an OB of that name which is imported straight into its own group.
    /// </summary>
}
