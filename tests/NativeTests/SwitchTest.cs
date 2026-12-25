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
        ollama.Use(async (http,next) => {
            if (http.Request.Headers.ContainsKey("Authorization")) leaked=true;
            await next();
        });
        ollama.MapGet("/api/version",()=>new {version="0.11.0"});
        ollama.MapGet("/api/ps",()=>new {models=Array.Empty<string>()});
        ollama.MapGet("/api/tags",()=>new {models=new[]{new {name="toy:latest",size=500000}}});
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
            async Task Switch(bool enabled,int layers,HttpStatusCode expected=HttpStatusCode.OK) {
                var doc=await management.GetFromJsonAsync<JsonObject>(settings);
                var cfg=doc!["settings"]!;
                cfg["nativeLlamaEnabled"]=enabled;
                cfg["nativeLlamaContextTokens"]=1024;
                cfg["nativeLlamaGpuLayers"]=layers;
                cfg["nativeLlamaThreads"]=1;
                using var result=await management.PutAsJsonAsync(settings,new {revision=doc["revision"],settings=cfg});
                if (result.StatusCode!=expected) throw new Exception(await result.Content.ReadAsStringAsync());
            }
            async Task Chat(bool native) {
                using var result=await client.PostAsJsonAsync("api/chat",new {model=native ? "gateway-private:latest" : "toy:latest",stream=false,
                    messages=new[]{new {role="user",content="Hello!"}},options=new {num_predict=3}});
                var text=await result.Content.ReadAsStringAsync();
                if (!result.IsSuccessStatusCode || text.Contains("Ollama")==native) throw new Exception("Unexpected backend: "+text);
            }
            await Chat(false);
            await Switch(true,-2,HttpStatusCode.BadRequest);
            await Switch(true,0);
            using var invalid=await client.PostAsJsonAsync("api/chat",new {model="not-installed",messages=new[]{new {role="user",content="hello"}},stream=false});
            if (invalid.IsSuccessStatusCode || calls!=1) throw new Exception("Unsupported model fell back to Ollama");
            await Chat(true);
            var ps=await client.GetFromJsonAsync<JsonNode>("api/ps");
            if (ps!["models"]![0]!["context_length"]!.GetValue<int>()!=1024) throw new Exception("Incorrect native readiness");
            await Switch(false,-1);
            await Chat(false);
            if (calls!=2 || leaked) throw new Exception("Unexpected Ollama traffic");
        } finally {
            if (!process.HasExited) process.Kill(true);
            await process.WaitForExitAsync();
            await ollama.StopAsync();
        }
    }
}
