using TiaOpenness.Server;

namespace TiaOpenness.Tests;

public class CompilerMessageTests
{
    private sealed class Message
    {
        public string State { get; set; } = "";
        public string Description { get; set; } = "";
        public string Path { get; set; } = "";
        public int LineNumber { get; set; }
        public List<Message> Messages { get; set; } = new();
    }

    private sealed class Result
    {
        public List<Message> Messages { get; set; } = new();
    }

    [Fact]
    public void ExtractCompilerMessages_KeepsNestedWarningsAndErrors()
    {
        var result = new Result
        {
            Messages = new()
            {
                new Message
                {
                    State = "Warning", Description = "Compiling finished (errors: 1; warnings: 1)",
                    Messages = new()
                    {
                        new Message { State = "Warning", Path = "FB_ST60_Auto", LineNumber = 12,
                            Description = "Unused value" },
                        new Message { State = "Error", Path = "FB_ST60_Auto", LineNumber = 24,
                            Description = "Unknown pin" },
                    },
                },
            },
        };

        var messages = BlockService.ExtractCompilerMessages(result);
        Assert.Equal(2, messages.Count);
        Assert.Equal("Warning", messages[0].State);
        Assert.Equal("12", messages[0].Line);
        Assert.Equal("Unused value", messages[0].Description);
        Assert.Equal("Error", messages[1].State);
        Assert.Equal("Unknown pin", messages[1].Description);
    }
}
