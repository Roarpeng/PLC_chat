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
            if (!File.Exists(source) || obs.Count == 0 || obs.Any(item => !File.Exists(item)))
                throw new FileNotFoundException("SCL source and OB XML must exist");
            if (Directory.Exists(Path.Combine(directory, name)))
                throw new IOException("Target project exists. Use a new project name.");
            var created = projects.CreateProject(directory, name);
            if (!Record("create", created, created.Ok)) return receipt;
            receipt["project"] = created.ProjectPath ?? "";
            var device = projects.CreateDevice(typeId, "AcceptancePLC");
            if (!Record("device", device, device.Ok)) return receipt;
            var generated = blocks.GenerateBlocksFromSource(source);
            if (!Record("source", generated, generated.Ok)) return receipt;
            foreach (var ob in obs)
            {
                var imported = blocks.ImportXml(ob, kindHint: "block");
                if (!Record("ob", imported, imported.Ok)) return receipt;
            }
            var compiled = blocks.CompilePlcSoftwareStrict();
            if (!Record("compile", compiled, compiled.Ok)) return receipt;
            var saved = projects.SaveProject();
            if (!Record("save", saved, saved.Ok)) return receipt;
            var archived = projects.ArchiveProject(archiveDir, name + ".zap19");
            if (!Record("archive", archived, archived.Ok)) return receipt;
            var closed = projects.CloseProject();
            if (!Record("close", closed, closed.Ok)) return receipt;
            var reopened = projects.OpenProject(created.ProjectPath!);
            if (!Record("reopen", reopened, reopened.Ok)) return receipt;
            var listing = blocks.ListBlocks();
            if (!Record("blocks", listing, listing.Ok)) return receipt;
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
