using LocalFirstAiGateway.Management;
using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Text.Json.Nodes;

internal static class SwitchTest
{
    // Use the real management endpoint, router, proxy and native service.
    public static async Task Run(string root, string agentToken) {
        var builder=WebApplication.CreateSlimBuilder();
        builder.Logging.ClearProviders();
        await using var ollama=builder.Build();
        ollama.Urls.Add("http://127.0.0.1:0");
        var calls=0;
        var leaked=false;
        var loaded=true;
        var foreign=true;
        var tagsOnline=true;
        var failUnload=true;
        var unloading=new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var release=new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        ollama.Use(async (http,next) => {
            if (http.Request.Headers.ContainsKey("Authorization")) leaked=true;
            await next();
        });
        ollama.MapGet("/api/version",()=>new {version="0.11.0"});
        ollama.MapGet("/api/ps",()=>new {models=foreign ? new[]{"toy:latest","other:latest"}.Select(name=>new {name}) :
            (loaded ? new[]{"toy:latest"} : Array.Empty<string>()).Select(name=>new {name})});
        ollama.MapGet("/api/tags",()=>tagsOnline ? Results.Json(new {models=new[]{new {name="toy:latest",size=500000}}}) : Results.StatusCode(503));
        ollama.MapPost("/api/generate",async (JsonObject body)=>{
            if (body["model"]?.ToString()!="toy:latest" || body["prompt"]?.ToString()!="" || body["keep_alive"]?.ToString()!="0")
                throw new Exception("Unsafe unload");
            if (failUnload) return Results.StatusCode(503);
            unloading.TrySetResult();
            await release.Task.WaitAsync(TimeSpan.FromSeconds(5));
            loaded=false;
            return Results.Json(new {done=true});
        });
        ollama.MapPost("/api/chat",()=> {
            Interlocked.Increment(ref calls);
            return new {message=new {role="assistant",content="Ollama"},done=true};
        });
        await ollama.StartAsync();
        using var port=new TcpListener(IPAddress.Loopback,0);
        port.Start();
        var url="http://127.0.0.1:"+((IPEndPoint)port.LocalEndpoint).Port;
        port.Stop();
        var admin=Guid.NewGuid().ToString();
        var start=new ProcessStartInfo("dotnet") {
            ArgumentList={typeof(LocalFirstAiGateway.Management.RuntimeSettings).Assembly.Location},
            WorkingDirectory=root, UseShellExecute=false,
            Environment={
                ["Urls"]=url,["Gateway__Upstream"]=ollama.Urls.Single()+"/",
                ["Gateway__Mac"]="02:00:00:00:00:01",["Gateway__Broadcast"]="127.0.0.1",
                ["Gateway__CacheDirectory"]=Path.Combine(root,"cache"),["Gateway__WakeEnabled"]="false",
                ["Management__StateFile"]=Path.Combine(root,"settings.json"),["Management__Token"]=admin,
                ["Routing__LocalModel"]="toy:latest",["PowerAgent__Token"]=agentToken,
                ["Logging__LogLevel__Default"]="Warning"
            }
        };
        using var process=Process.Start(start)!;
        try {
            using var client=new HttpClient(new SocketsHttpHandler{UseProxy=false}) {BaseAddress=new(url),Timeout=TimeSpan.FromSeconds(15)};
            using var management=new HttpClient(new SocketsHttpHandler{UseProxy=false}) {BaseAddress=new(url)};
            management.DefaultRequestHeaders.Authorization=new AuthenticationHeaderValue("Bearer",admin);
            for (int i=0;i<100;i++) {
                if (process.HasExited) throw new Exception("Gateway exited early");
                try { using var health=await client.GetAsync("health"); if (health.IsSuccessStatusCode) break; }
                catch (HttpRequestException) {}
                await Task.Delay(100);
            }
            const string settings="gateway/manage/settings";
            async Task Switch(bool enabled,int layers,HttpStatusCode expected=HttpStatusCode.OK,string? model=null) {
                var doc=await management.GetFromJsonAsync<JsonObject>(settings);
                var cfg=doc!["settings"]!;
                if(model!=null) {
                    cfg["localModel"]=model;
                    cfg["profiles"]!["voice"]!["localModelOverride"]=model;
                    cfg["profiles"]!["voice-private"]!["localPool"]=model;
                }
                cfg["nativeLlamaEnabled"]=enabled;
                cfg["nativeLlamaContextTokens"]=1024;
                cfg["nativeLlamaGpuLayers"]=layers;
                cfg["nativeLlamaThreads"]=1;
                using var result=await management.PutAsJsonAsync(settings,new {revision=doc["revision"],settings=cfg});
                if (result.StatusCode!=expected) throw new Exception(await result.Content.ReadAsStringAsync());
            }
            async Task VerifySelection(bool native,string model) {
                var doc=await management.GetFromJsonAsync<JsonObject>(settings);
                var cfg=doc!["settings"]!;
                if ((bool)cfg["nativeLlamaEnabled"]! != native || cfg["localModel"]!.ToString()!=model ||
                    cfg["profiles"]!["voice"]!["localModelOverride"]!.ToString()!=(native ? model : "") ||
                    cfg["profiles"]!["voice-private"]!["localPool"]!.ToString()!=(native ? model : ""))
                    throw new Exception("Incorrect backend model selection");
                using var agent=new HttpClient { BaseAddress=new(url) };
                agent.DefaultRequestHeaders.Authorization=new AuthenticationHeaderValue("Bearer",agentToken);
                using var reply=await agent.PostAsJsonAsync("gateway/agent/heartbeat",new {transitionId=Guid.NewGuid(),previousState="unknown",
                    transitionAgeSeconds=1,safeToRestore=false,inhibitionActive=false,ollamaReachable=true});
                if(!reply.IsSuccessStatusCode || (bool)(await reply.Content.ReadFromJsonAsync<JsonObject>())!["nativeLlamaEnabled"]! != native)
                    throw new Exception("Agent directive did not follow switch");
            }
            async Task Chat(bool native) {
                using var result=await client.PostAsJsonAsync("api/chat",new {model=native ? "gateway-private:latest" : "toy:latest",stream=false,
                    messages=new[]{new {role="user",content="Hello!"}},options=new {num_predict=3}});
                var text=await result.Content.ReadAsStringAsync();
                if (!result.IsSuccessStatusCode || text.Contains("Ollama")==native) throw new Exception("Unexpected backend: "+text);
            }
            await Chat(false);
            await Switch(true,-2,HttpStatusCode.BadRequest);
            await Switch(true,0,HttpStatusCode.Conflict); // unrelated runner
            foreign=false;
            await Switch(true,0,HttpStatusCode.Conflict); // unload failed
            await VerifySelection(false,"toy:latest");
            failUnload=false;
            var switching=Switch(true,0);
            await unloading.Task.WaitAsync(TimeSpan.FromSeconds(4));
            await VerifySelection(false,"toy:latest");
            await Switch(true,0,HttpStatusCode.Conflict);
            using var blocked=await client.PostAsJsonAsync("api/chat",new {model="toy:latest"});
            if (blocked.StatusCode!=HttpStatusCode.ServiceUnavailable) throw new Exception("Inference raced unload");
            release.SetResult();
            await switching;
            if(loaded) throw new Exception("Ollama runner still loaded");
            await Switch(true,0,model:"tools:latest");
            await VerifySelection(true,"tools:latest");
            using var invalid=await client.PostAsJsonAsync("api/chat",new {model="not-installed",messages=new[]{new {role="user",content="hello"}},stream=false});
            if (invalid.IsSuccessStatusCode || calls!=1) throw new Exception("Unsupported model fell back to Ollama");
            await Chat(true);
            var ps=await client.GetFromJsonAsync<JsonNode>("api/ps");
            if (ps!["models"]![0]!["context_length"]!.GetValue<int>()!=1024) throw new Exception("Incorrect native readiness");
            tagsOnline=false;
            await Switch(false,-1,HttpStatusCode.Conflict);
            await VerifySelection(true,"tools:latest");
            if ((await client.GetFromJsonAsync<JsonNode>("api/ps"))!["models"]!.AsArray().Count!=1) throw new Exception("Unloaded before verifying destination");
            tagsOnline=true;
            await Switch(false,-1);
            await VerifySelection(false,"toy:latest");
            var persisted=new SettingsStore(Path.Combine(root,"settings.json"),new RuntimeSettings());
            if(persisted.Current.InactiveModels?.DefaultModel!="tools:latest") throw new Exception("Lost saved selection");
            await Chat(false);
            await Switch(true,0);
            await VerifySelection(true,"tools:latest");
            await Switch(false,-1);
            await VerifySelection(false,"toy:latest");
            if (calls!=2 || leaked) throw new Exception("Unexpected Ollama traffic");
        } finally {
            if (!process.HasExited) process.Kill(true);
            await process.WaitForExitAsync();
            await ollama.StopAsync();
        }
    }
}
