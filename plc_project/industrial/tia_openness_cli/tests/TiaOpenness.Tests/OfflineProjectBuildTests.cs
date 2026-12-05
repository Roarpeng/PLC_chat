using TiaOpenness.Server;

namespace TiaOpenness.Tests;

public class OfflineProjectBuildTests
{
    [Fact]
    public void ExistingProjectIsRejectedBeforeConnectingToPortal()
    {
        var root = Path.Combine(Path.GetTempPath(), "tool-cell-" + Guid.NewGuid().ToString("N"));
        var project = Path.Combine(root, "Existing");
        Directory.CreateDirectory(project);
        var marker = Path.Combine(project, "Existing.ap19");
        var source = Path.Combine(root, "source.scl");
        var ob = Path.Combine(root, "ob.xml");
        File.WriteAllText(marker, "keep");
        File.WriteAllText(source, "source");
        File.WriteAllText(ob, "ob");
        try
        {
            using var connection = new TiaConnection();
            var projects = new ProjectService(connection);
            var receipt = OfflineProjectBuild.Run(projects, new BlockService(projects), new()
            {
                ["dir"] = root, ["name"] = "Existing", ["scl"] = source,
                ["ob"] = ob, ["type-id"] = "test", ["archive-dir"] = root,
            });
            Assert.False((bool)receipt["ok"]);
            Assert.Contains("exists", (string)receipt["error"]);
            Assert.False(connection.IsConnected);
            Assert.Equal("keep", File.ReadAllText(marker));
        }
        finally
        {
            File.Delete(marker);
            File.Delete(source);
            File.Delete(ob);
            Directory.Delete(project);
            Directory.Delete(root);
        }
    }

    [Fact]
    public void DeletingFactoryDefaultBlocksFailsClosedWithoutAnOpenProject()
    {
        using var connection = new TiaConnection();
        var projects = new ProjectService(connection);
        var result = new BlockService(projects).DeleteBlocksAnywhere(new[] { "Main", " Startup " });
        Assert.False(result.Ok);
        Assert.Empty(result.Removed);
        Assert.Contains("No project open", result.Error!);
        Assert.False(connection.IsConnected);
    }

    [Fact]
    public void MissingTagTableOrGroupMapFailsClosedBeforeConnectingToPortal()
    {
        var root = Path.Combine(Path.GetTempPath(), "tool-cell-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        var source = Path.Combine(root, "source.scl");
        var ob = Path.Combine(root, "ob.xml");
        File.WriteAllText(source, "source");
        File.WriteAllText(ob, "ob");
        try
        {
            using var connection = new TiaConnection();
            var projects = new ProjectService(connection);
            var receipt = OfflineProjectBuild.Run(projects, new BlockService(projects), new()
            {
                ["dir"] = root, ["name"] = "NewProj", ["scl"] = source,
                ["ob"] = ob, ["type-id"] = "test", ["archive-dir"] = root,
                ["tag-table"] = Path.Combine(root, "missing_tags.xml"),
            });
            Assert.False((bool)receipt["ok"]);
            Assert.Contains("Tag table XML not found", (string)receipt["error"]);
            Assert.False(connection.IsConnected);
        }
        finally
        {
            File.Delete(source);
            File.Delete(ob);
            Directory.Delete(root);
        }
    }
}
