using System.Reflection;
using TiaOpenness.Server;
using Xunit;

namespace TiaOpenness.Tests;

/// <summary>
/// OnlineService 经反射调用 FastWriteback 的私有独占访问方法（FastWriteback.cs 是 sha256 冻结的存量链文件，
/// 不能为调试闭环改可见性）。这里钉住反射依赖的形状：方法改名或签名变了，先在这里红，而不是在真机下载时才炸。
/// </summary>
public class OnlineServiceTests
{
    private const BindingFlags HiddenStatic = BindingFlags.Static | BindingFlags.NonPublic;

    [Fact]
    public void FastWritebackKeepsThePrivateExclusiveAccessHelpersThatOnlineServiceBindsTo()
    {
        var acquire = typeof(FastWriteback).GetMethod("TryAcquireExclusiveAccess", HiddenStatic);
        var release = typeof(FastWriteback).GetMethod("ReleaseExclusiveAccess", HiddenStatic);

        Assert.NotNull(acquire);
        Assert.NotNull(release);
        // 仍是私有：冻结文件没有被改成 internal 来迁就调用方。
        Assert.True(acquire!.IsPrivate);
        Assert.True(release!.IsPrivate);
        Assert.Equal(typeof(TiaConnection), acquire.GetParameters()[0].ParameterType);
        Assert.Equal(typeof(string), acquire.GetParameters()[1].ParameterType);
        // 返回 (object? Lease, string? SkipReason) 二元组。
        Assert.Equal(typeof(ValueTuple<object?, string?>), acquire.ReturnType);
        Assert.Single(release.GetParameters());
        Assert.Equal(typeof(object), release.GetParameters()[0].ParameterType);
    }

    [Fact]
    public void OnlineServiceOwnsThinWrappersWithTheSameShape()
    {
        var online = typeof(OnlineService);
        var acquire = online.GetMethod("AcquireExclusiveAccess", HiddenStatic);
        var release = online.GetMethod("ReleaseExclusiveAccess", HiddenStatic);

        Assert.NotNull(acquire);
        Assert.NotNull(release);
        Assert.Equal(typeof(ValueTuple<object?, string?>), acquire!.ReturnType);
        Assert.Equal(2, acquire.GetParameters().Length);
        Assert.Equal(typeof(void), release!.ReturnType);
    }
}
