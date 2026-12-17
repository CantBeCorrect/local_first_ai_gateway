using System.Text.Json.Nodes;
namespace LocalFirstAiGateway.Routing;
public static class VoiceResponsePolicy {
    // Opt-in guidance, not a token cap: never truncate a tool call or a response.
    public static bool Apply(JsonObject input,int words) {
        if(words<=0 || input["format"] is not null || input["response_format"] is not null || input["messages"] is not JsonArray {Count:>0} messages) return false;
        string instruction=$"For spoken replies, be concise: aim for at most {words} words unless the user needs more detail. Use plain spoken text without Markdown, asterisks, bullet lists, or headings. Preserve accuracy, necessary safety information, and all required tool calls.";
        if(messages[0] is JsonObject first && first["role"]?.ToString()=="system") {
            if(first["content"] is not JsonValue v || !v.TryGetValue<string>(out var text) || text is null) return false;
            first["content"]=text+"\n\n"+instruction;
        } else messages.Insert(0,new JsonObject { ["role"]="system",["content"]=instruction });
        return true;
    }
}
