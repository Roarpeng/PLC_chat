using System.Text.Json;
using TiaOpenness.Models;

namespace TiaOpenness.Server;

/// <summary>Build a new offline project in one owned Portal session, retaining every native receipt.</summary>
internal static class OfflineProjectBuild
{
    internal static Dictionary<string, object> Run(
        ProjectService projects, BlockService blocks, Dictionary<string, string> options)
    {
        var stages = new List<object>();
        var receipt = new Dictionary<string, object> { ["ok"] = false, ["stages"] = stages };
        string Required(string key)
        {
            if (!options.TryGetValue(key, out var value) || string.IsNullOrWhiteSpace(value))
                throw new ArgumentException($"Missing --{key}");
            return value;
        }
        bool Record(string stage, object result, bool ok)
        {
            stages.Add(new { stage, ok, result });
            Console.WriteLine(JsonSerializer.Serialize(new { stage, ok }, JsonDefaults.Options));
            return ok;
        }
        try
        {
            var directory = Path.GetFullPath(Required("dir"));
            var name = Required("name");
            if (name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || Path.GetFileName(name) != name)
                throw new ArgumentException("Project name must be a single directory name");
            var source = Path.GetFullPath(Required("scl"));
            // --ob takes one OB XML or several separated by ';'. They are imported in the order given.
            var obs = Required("ob")
                .Split(new[] { ';' }, StringSplitOptions.RemoveEmptyEntries)
                .Select(item => Path.GetFullPath(item.Trim()))
                .ToList();
            var typeId = Required("type-id");
            var archiveDir = Path.GetFullPath(Required("archive-dir"));
            options.TryGetValue("tag-table", out var tagTableRaw);
            var tagTablePath = string.IsNullOrWhiteSpace(tagTableRaw) ? null : Path.GetFullPath(tagTableRaw);
            options.TryGetValue("group-map", out var groupMapRaw);
            var groupMapPath = string.IsNullOrWhiteSpace(groupMapRaw) ? null : Path.GetFullPath(groupMapRaw);
            if (!File.Exists(source) || obs.Count == 0 || obs.Any(item => !File.Exists(item)))
                throw new FileNotFoundException("SCL source and OB XML must exist");
            if (tagTablePath is not null && !File.Exists(tagTablePath))
                throw new FileNotFoundException($"Tag table XML not found: {tagTablePath}");
            if (groupMapPath is not null && !File.Exists(groupMapPath))
                throw new FileNotFoundException($"Block group map JSON not found: {groupMapPath}");
            Dictionary<string, string>? groupMap = null;
            if (groupMapPath is not null)
            {
                groupMap = JsonSerializer.Deserialize<Dictionary<string, string>>(File.ReadAllText(groupMapPath));
            }
            if (Directory.Exists(Path.Combine(directory, name)))
                throw new IOException("Target project exists. Use a new project name.");
            var created = projects.CreateProject(directory, name);
            if (!Record("create", created, created.Ok)) return receipt;
            receipt["project"] = created.ProjectPath ?? "";
            // 下载到仿真实例的前提（S7-PLCSIM Advanced 手册 3.6 / 6.1.3）：Openness 新建的工程默认不勾
            // “编译块时支持仿真”，不打开的话块不是按仿真目标编译的。
            var simulationSupport = projects.SimulationSupport(enable: true);
            if (!Record("simulationSupport", new { simulationSupport.Ok, simulationSupport.Enabled, simulationSupport.Changed, simulationSupport.Error }, simulationSupport.Ok && simulationSupport.Enabled)) return receipt;
            var device = projects.CreateDevice(typeId, "AcceptancePLC");
            if (!Record("device", device, device.Ok)) return receipt;
            if (tagTablePath is not null)
            {
                var importedTags = blocks.ImportXml(tagTablePath, overwrite: true, kindHint: "tags");
                if (!Record("tag_table", importedTags, importedTags.Ok)) return receipt;
            }
            var generated = blocks.GenerateBlocksFromSource(source);
            if (!Record("source", generated, generated.Ok)) return receipt;
            var obNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var ob in obs)
            {
                obNames.Add(Path.GetFileNameWithoutExtension(ob));
            }
            // ImportOptions.Override only replaces a same-name block inside the target group, and a new
            // CPU ships with OB1 "Main" in the root group. The project was created above, so any block
            // found under an OB name is a factory default.
            var defaults = blocks.DeleteBlocksAnywhere(obNames);
            if (!Record("defaults", new { defaults.Ok, defaults.Removed, defaults.Error }, defaults.Ok)) return receipt;
            foreach (var ob in obs)
            {
                var obName = Path.GetFileNameWithoutExtension(ob);
                string? obGroup = null;
                if (groupMap is not null)
                {
                    groupMap.TryGetValue(obName, out obGroup);
                }
                var imported = blocks.ImportXml(ob, overwrite: true, kindHint: "block", softwareUnit: obGroup);
                if (!Record("ob", imported, imported.Ok)) return receipt;
            }
            var compiled = blocks.CompilePlcSoftwareStrict();
            if (!Record("compile", compiled, compiled.Ok)) return receipt;
            if (groupMap is not null && groupMap.Count > 0)
            {
                var moveEntries = new List<object>();
                var allMoved = true;
                foreach (var entry in groupMap.OrderBy(item => item.Key, StringComparer.Ordinal))
                {
                    if (obNames.Contains(entry.Key))
                    {
                        continue;
                    }
                    var (moved, moveError) = blocks.MoveBlockToGroup(entry.Key, entry.Value);
                    // A move re-imports the block, which leaves every block that refers to it uncompiled, and an
                    // uncompiled block cannot be exported for its own move. Compile, then try that block once more.
                    var retried = false;
                    if (!moved)
                    {
                        retried = true;
                        blocks.CompilePlcSoftwareStrict();
                        (moved, moveError) = blocks.MoveBlockToGroup(entry.Key, entry.Value);
                    }
                    moveEntries.Add(new { block = entry.Key, group = entry.Value, ok = moved, retried, error = moveError });
                    if (!moved)
                    {
                        allMoved = false;
                    }
                }
                if (!Record("organize", new { ok = allMoved, moved = moveEntries }, allMoved)) return receipt;
                var compiledOrganized = blocks.CompilePlcSoftwareStrict();
                if (!Record("compile_organized", compiledOrganized, compiledOrganized.Ok)) return receipt;
            }
            var saved = projects.SaveProject();
            if (!Record("save", saved, saved.Ok)) return receipt;
            // 先关再开、核对块，最后归档。刚建完存盘就归档会偶发 “Could not find file <归档名>”（2026-12-05：同一个
            // 工程单独打开再归档两次都成功），重开之后归档是已知可靠的顺序；仍失败就再重开重试一次。
            var closed = projects.CloseProject();
            if (!Record("close", closed, closed.Ok)) return receipt;
            var reopened = projects.OpenProject(created.ProjectPath!);
            if (!Record("reopen", reopened, reopened.Ok)) return receipt;
            var listing = blocks.ListBlocks();
            if (!Record("blocks", listing, listing.Ok)) return receipt;
            var archived = projects.ArchiveProject(archiveDir, name + ".zap19");
            if (!archived.Ok && projects.CloseProject().Ok && projects.OpenProject(created.ProjectPath!).Ok)
            {
                archived = projects.ArchiveProject(archiveDir, name + ".zap19");
            }
            if (!Record("archive", archived, archived.Ok)) return receipt;
            receipt["ok"] = true;
            return receipt;
        }
        catch (Exception ex)
        {
            receipt["error"] = ex.Message;
            return receipt;
        }
        finally
        {
            if (projects.IsProjectOpen) projects.CloseProject();
        }
    }
}
