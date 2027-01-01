using LocalFirstAiGateway.Management;
using LocalFirstAiGateway.Routing;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

static void Check(bool ok,string message) {
    if (!ok) throw new Exception(message);
}
var chat = new NativeChat("/api/chat",JsonNode.Parse("""
    {"model":"toy","messages":[{"role":"assistant","content":"","tool_calls":[{"function":{"name":"light","arguments":{"on":true}}}]},
    {"role":"tool","content":"ok","tool_name":"light"}],"think":false,"id_slot":42,"chat_template":"invalid"}
    """)!.AsObject());
var request=JsonNode.Parse(chat.Command()[1..])!;
var messages=request["messages"]!;
Check(messages[0]!["tool_calls"]![0]!["id"]!.ToString()==messages[1]!["tool_call_id"]!.ToString() &&
    request["id_slot"]==null && request["chat_template"]==null,"Untrusted parameters or lost tool link");
foreach (var argsFragment in new[]{"{\"on\":","true}"}) {
    var delta=new {tool_calls=new[]{new {index=0,function=new {name=argsFragment[0]=='{'?"light":null,arguments=argsFragment}}}};
    Check(chat.Accept(JsonContentNode(new {choices=new[]{new {delta}}}))==null,"Premature tool dispatch");
}
chat.Accept(JsonContentNode(new {choices=new[]{new {finish_reason="tool_calls"}}}));
var frames=chat.Finish().ToList();
Check(frames.Count==2 && frames[0]["message"]!["tool_calls"]![0]!["function"]!["arguments"]!["on"]!.GetValue<bool>() &&
    frames[1]["done"]!.GetValue<bool>(),"Fragmented tool arguments");
// Verify RuntimeSettings MoE validation and NativeDesktopTransport X-Native-Moe-* header forwarding.
{
    var validMoe = new RuntimeSettings {
        NativeLlamaEnabled = true, NativeLlamaMoeCacheMode = "auto", NativeLlamaMoeCacheMiB = 4096,
        NativeLlamaMoeCpuLayers = 12, NativeLlamaMoeCacheCpuSharePercent = 30, NativeLlamaMoeVramReserveMiB = 0,
        NativeLlamaMoeCacheWarmup = false, NativeLlamaMoeDirectIo = "on", LocalPoolHeadroomMiB = 2048,
        VoiceGpuConcurrentWhisper = true, AudioDesktopSttEnabled = true, AudioDesktopSttGpuEnabled = true, AudioDesktopSttMinFreeVramMiB = 1024
    };
    RuntimeSettings.Validate(validMoe);
    foreach (var bad in new[] {
        validMoe with { NativeLlamaMoeCacheMode = "bogus" },
        validMoe with { NativeLlamaMoeCacheMiB = -1 },
        validMoe with { NativeLlamaMoeCpuLayers = -2 },
        validMoe with { NativeLlamaMoeCacheCpuSharePercent = 101 },
        validMoe with { NativeLlamaMoeVramReserveMiB = -1 },
        validMoe with { NativeLlamaMoeDirectIo = "invalid" }
    }) {
        bool rejected = false;
        try { RuntimeSettings.Validate(bad); } catch (SettingsException) { rejected = true; }
        Check(rejected, "Invalid MoE setting accepted");
    }
    HttpRequestMessage? captured = null;
    var probeHandler = new NativeDesktopTransport(new Uri("http://127.0.0.1:11434/"), "test-token", () => validMoe) {
        InnerHandler = new CaptureHandler(req => { captured = req; return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent("{\"models\":[]}") }; })
    };
    using var probeClient = new HttpClient(probeHandler) { BaseAddress = new Uri("http://127.0.0.1:11434/") };
    _ = await probeClient.GetAsync("api/ps");
    Check(captured is not null, "Transport did not dispatch request");
    Check(captured!.Headers.GetValues("X-Native-Moe-Mode").Single() == "auto", "Missing X-Native-Moe-Mode");
    Check(captured.Headers.GetValues("X-Native-Moe-Cache-MiB").Single() == "4096", "Missing X-Native-Moe-Cache-MiB");
    Check(captured.Headers.GetValues("X-Native-Moe-Cpu-Layers").Single() == "12", "Missing X-Native-Moe-Cpu-Layers");
    Check(captured.Headers.GetValues("X-Native-Moe-Cpu-Share").Single() == "30", "Missing X-Native-Moe-Cpu-Share");
    Check(captured.Headers.GetValues("X-Native-Moe-Reserve-MiB").Single() == "3072", "Expected headroom(2048)+whisper(1024)=3072 reserve");
    Check(captured.Headers.GetValues("X-Native-Moe-Warmup").Single() == "0", "Missing X-Native-Moe-Warmup");
    Check(captured.Headers.GetValues("X-Native-Moe-Direct-Io").Single() == "on", "Missing X-Native-Moe-Direct-Io");
    // PrefixHash matches identical system+tools prefixes across different user turns, and diverges on system/tool changes.
    var pA = JsonNode.Parse("""{"messages":[{"role":"system","content":"Area: Livingroom"},{"role":"user","content":"turn on tv"}],"tools":[{"type":"function","function":{"name":"control"}}]}""")!.AsObject();
    var pB = JsonNode.Parse("""{"messages":[{"role":"system","content":"Area: Livingroom"},{"role":"user","content":""}],"tools":[{"type":"function","function":{"name":"control"}}]}""")!.AsObject();
    var pC = JsonNode.Parse("""{"messages":[{"role":"system","content":"Area: Office"},{"role":"user","content":""}],"tools":[{"type":"function","function":{"name":"control"}}]}""")!.AsObject();
    Check(NativeDesktop.PrefixHash(pA) == NativeDesktop.PrefixHash(pB), "PrefixHash should ignore user text");
    Check(NativeDesktop.PrefixHash(pA) != NativeDesktop.PrefixHash(pC), "PrefixHash should detect different system prompt");
}
static JsonNode JsonContentNode(object data) => System.Text.Json.JsonSerializer.SerializeToNode(data)!;

if (args.Length == 1 && args[0] == "--unit") { Console.WriteLine("Native unit checks passed."); return; }
if (args.Length != 3) throw new ArgumentException("Supply worker executable and synthetic GGUF paths");
var root=Directory.CreateTempSubdirectory();
try {
    var blobs=Directory.CreateDirectory(Path.Combine(root.FullName,"blobs"));
    void Register(string name,string path) {
        var dir=Directory.CreateDirectory(Path.Combine(root.FullName,"manifests","registry.ollama.ai","library",name));
        var digest=Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(path)));
        File.Copy(path,Path.Combine(blobs.FullName,"sha256-"+digest));
        File.WriteAllText(Path.Combine(dir.FullName,"latest"),JsonContentNode(new {layers=new[]{
            new {mediaType="application/vnd.ollama.image.model",digest="sha256:"+digest}}}).ToJsonString());
    }
    Register("toy",args[1]);
    Register("tools",args[2]);
    // Ollama on Windows copies v2 manifests into the tag tree. Exercise
    // both a regular one and a list pointing to a digest-verified child.
    var v2=Directory.CreateDirectory(Path.Combine(root.FullName,"manifests-v2","ollama.com","library"));
    var toy=File.ReadAllBytes(Path.Combine(root.FullName,"manifests","registry.ollama.ai","library","toy","latest"));
    var variant=Convert.ToHexStringLower(SHA256.HashData(toy));
    File.WriteAllBytes(Path.Combine(blobs.FullName,"sha256-"+variant),toy);
    var imported=Directory.CreateDirectory(Path.Combine(v2.FullName,"current"));
    File.WriteAllBytes(Path.Combine(imported.FullName,"latest"),toy);
    File.WriteAllText(Path.Combine(imported.FullName,"multi"),JsonContentNode(new {
        manifests=new[]{new {runner="mlx",digest="ignored"},new {runner="llamacpp",digest="sha256:"+variant}}
    }).ToJsonString());
    File.WriteAllText(Path.Combine(imported.FullName,"broken"),JsonContentNode(new {
        manifests=new[]{new {runner="llamacpp",digest="sha256:../invalid"}}
    }).ToJsonString());
    var verifier=Path.Combine(root.FullName,"key");
    var token=Guid.NewGuid().ToString();
    File.WriteAllBytes(verifier,SHA256.HashData(SHA256.HashData(Encoding.UTF8.GetBytes("lfag-native-v1|"+token))));
    {
    await using var desktop=await NativeDesktop.StartAsync(IPAddress.Loopback,11437,root.FullName,Path.GetFullPath(args[0]),verifier);
    var cfg=new RuntimeSettings {NativeLlamaEnabled=true, NativeLlamaGpuLayers=0, NativeLlamaThreads=1, NativeLlamaContextTokens=1024};
    var upstream=new Uri("http://127.0.0.1:11434/");
    var handler=new NativeDesktopTransport(upstream,token,()=>cfg){InnerHandler=new SocketsHttpHandler{UseProxy=false}};
    using var client=new HttpClient(handler){BaseAddress=upstream,Timeout=TimeSpan.FromSeconds(30)};
    Check((await client.GetAsync("http://127.0.0.1:11437/api/ps")).StatusCode==HttpStatusCode.Unauthorized,"Direct access");
    async Task<JsonNode> Send(string path,object? data=null) {
        using var res=data==null?await client.GetAsync(path):await client.PostAsJsonAsync(path,data);
        var text=await res.Content.ReadAsStringAsync();
        Check(res.IsSuccessStatusCode,path+" "+text);
        return JsonNode.Parse(text)!;
    }
    var tags=(await Send("api/tags"))["models"]!.AsArray().Select(m=>m!["name"]!.ToString()).ToArray();
    Check(tags.Contains("current:latest") && tags.Contains("current:multi") && !tags.Contains("current:broken"),"Ollama v2 inventory");
    Check((await Send("api/show",new {model="current:multi"}))["model_info"]!=null,"Ollama v2 metadata");
    const string model="toy:latest";
    Check((await Send("api/ps"))["models"]!.AsArray().Count==0,"Eager load");
    Check((await client.PostAsJsonAsync("api/generate",new {model="../toy",prompt=""})).StatusCode==HttpStatusCode.BadRequest,"Path traversal");
    await Send("api/generate",new {model,prompt="",stream=false});
    Check((int)(await Send("api/ps"))["models"]![0]!["context_length"]! == 1024,"Wrong context");
    var turns=new[]{new {role="system",content="A stable prefix for repeated chat requests."},new {role="user",content="hello"}};
    var options=new {num_predict=3,temperature=0};
    var tools=new[]{new {type="function",function=new {name="light",parameters=new {type="object"}}}};
    using var unsupported=await client.PostAsJsonAsync("api/chat",new {model,messages=turns,options,stream=false,tools});
    Check(unsupported.StatusCode==HttpStatusCode.BadRequest && (await unsupported.Content.ReadAsStringAsync()).Contains("tool definitions"),
        "Text-only template accepted tools");
    var first=await Send("api/chat",new {model,messages=turns,options,stream=false});
    Check((bool)first["done"]! && (int)first["eval_count"]!>0,"Buffered response");
    turns[1]=new {role="user",content="A different utterance"};
    using var stream=await client.PostAsJsonAsync("api/chat",new {model,messages=turns,options,stream=true});
    var lines=(await stream.Content.ReadAsStringAsync()).Split('\n',StringSplitOptions.RemoveEmptyEntries);
    var last=JsonNode.Parse(lines[^1])!;
    Check(lines.Length>1 && (bool)last["done"]! && (int)last["prompt_eval_cached_count"]!>0,"Cache miss or truncated stream: "+last);
    Check((await Send("v1/chat/completions",new {model,messages=turns,max_tokens=3}))["choices"]!=null,"OpenAI chat");
    Check((await Send("api/generate",new {model,prompt="Hi",raw=true,stream=false,options}))["response"]!=null,"Raw completion");
    var library=new ModelLibrary(client,upstream,Path.Combine(root.FullName,"journal"));
    await Send("api/generate",new {model="tools",prompt=""});
    var prefix=JsonContentNode(new {model="tools",messages=new[]{turns[0],new {role="user",content=""}},tools,options=new {num_ctx=1024}}).AsObject();
    cfg=cfg with {VoicePrefillEnabled=true,VoicePrefillBatchTokens=32};
    int count=await library.Prefill(prefix,false,default);
    Check(count>32,"No multi-batch native prefill");
    var withTools=await Send("api/chat",new {model="tools",messages=turns,options,stream=false,tools});
    Check((int)withTools["prompt_eval_cached_count"]!>=count-1,"Real request lost prefilled tool prefix");
    try { await library.Prefill(prefix,false,default); throw new Exception("Overwrote conversation KV"); } catch(SettingsException) {}
    var otherPrefix=JsonContentNode(new {model="tools",messages=new[]{new {role="system",content="A different satellite system prompt."},new {role="user",content=""}},tools,options=new {num_ctx=1024}}).AsObject();
    try { await library.Prefill(otherPrefix,false,default); throw new Exception("ColdOnly overwrote warm KV cache with another satellite prefix"); } catch(SettingsException) {}
    cfg=cfg with {VoicePrefillColdOnly=false};
    await library.Prefill(prefix,false,default);
    var withoutTools=await Send("api/chat",new {model="tools",messages=turns,options,stream=false});
    Check((int)withoutTools["prompt_eval_cached_count"]!<count,"Mismatched tools reused invalid prefix");
    Check((int)withTools["prompt_eval_count"]!>(int)withoutTools["prompt_eval_count"]!,"Dropped tool schema");
    await handler.UnloadAsync(CancellationToken.None);
    Check((await Send("api/ps"))["models"]!.AsArray().Count==0,"Unload failed");
    await SwitchTest.Run(root.FullName,token);
    Check((await Send("api/ps"))["models"]!.AsArray().Count==0,"Switch left the native worker loaded");
    Console.WriteLine($"Native smoke passed. Reused {last["prompt_eval_cached_count"]} prompt tokens.");
    }
    await StandaloneTest.Run(root.FullName,args[0],args[2]);
    await SharingTest.Run(root.FullName,args[0],args[2]);
} finally {
    // Windows can briefly retain the child gateway's working directory
    // after WaitForExitAsync. Retry only sharing violations or a directory
    // still waiting for its last child to disappear. Persistent failures fail CI.
    for (int attempt=0; ; attempt++) {
        try { Directory.Delete(root.FullName,recursive:true); break; }
        catch (IOException ex) when (OperatingSystem.IsWindows() && attempt<30 && (ex.HResult & 0xffff) is 32 or 145) {
            await Task.Delay(100);
        }
    }
}

sealed class CaptureHandler(Func<HttpRequestMessage, HttpResponseMessage> respond) : HttpMessageHandler {
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken) =>
        Task.FromResult(respond(request));
}
