using System.Net;
using System.Text.Json;
using System.Text;
using LocalFirstAiGateway.Management;

static void Check(bool condition,string message) { if(!condition) throw new Exception(message); }
var root=Path.Combine(Path.GetTempPath(),"model-library-test-"+Guid.NewGuid().ToString("N")); Directory.CreateDirectory(root);
try {
    var handler=new MockProvider(); using var http=new HttpClient(handler);
    var library=new ModelLibrary(http,new Uri("http://127.0.0.1:11434/"),Path.Combine(root,"jobs.json"));
    Check(ModelLibrary.ValidModel("qwen3:8b")&&!ModelLibrary.ValidModel("qwen3:cloud")&&!ModelLibrary.ValidModel("qwen3:8b-cloud")&&!ModelLibrary.ValidModel("https://evil.test/a")&&!ModelLibrary.ValidModel("gateway-private"),"Model name validation");
    var html="<a href=\"/library/qwen3\">Qwen</a><a href='/library/qwen3:8b'>8B</a><a href='/library/qwen3:8b-cloud'>Cloud</a><a href='https://evil.test/library/bad'>bad</a>";
    Check(ModelLibrary.ParseLibrary(html,null).Select(x=>x.Id).SequenceEqual(new[]{"qwen3"}),"Public catalog parsing");
    Check(ModelLibrary.ParseLibrary(html,"qwen3").Select(x=>x.Id).SequenceEqual(new[]{"qwen3:8b"}),"Tag parsing and cloud exclusion");
    var discovered=await library.Discover(ModelLibrary.Providers.Single(x=>x.Id=="openrouter"),"test-key",default);
    Check(discovered.Length==1 && discovered[0].Id=="org/model" && discovered[0].InputPrice==1m && discovered[0].Capabilities!.Contains("tools"),"Cloud catalog metadata");
    Check(handler.AuthChecks==2,"OpenRouter key and catalog endpoints authenticated");
    Check(!JsonSerializer.Serialize(discovered).Contains("test-key"),"No credentials in catalog");
    Check((await library.Local(default)).Length==1,"Remote/cloud inventory exclusion");
    var detail=await library.Detail("fake:latest",default); Check(detail.Context==8192 && detail.Capabilities!.Contains("completion"),"Local detail");
    var job=library.Begin("new:8b","select","simple",default,out var token); Check(job.State=="waiting_for_desktop","Queue state");
    job=library.Running(job); job=await library.Execute(job,token); library.Finish(job);
    Check(job.State=="completed" && (await library.Local(default)).Any(x=>x.Id=="new:8b"),"Pull then confirm installed");
    var bench=library.Begin("new:8b","benchmark","simple",default,out token); bench=library.Running(bench); bench=await library.Execute(bench,token); library.Finish(bench);
    Check(bench.TokensPerSecond==20 && bench.LoadSeconds==0.01,"Measured benchmark timings");
    var restarted=new ModelLibrary(http,new Uri("http://127.0.0.1:11434/"),Path.Combine(root,"jobs.json"));
    Check(restarted.Jobs[0].State=="completed"&&restarted.Jobs.Length==2,"Persistent results");
    var state=Path.Combine(root,"settings.json");
    var cfg=new RuntimeSettings {LocalModel="fake:latest",Providers=[new("test","https://api.openai.com/v1/chat/completions","sensitive-fixture-key",true,1,[new("m","mock-model")]) ]};
    var store=new SettingsStore(state,cfg); store.Commit(store.Prepare(new(store.Current.Revision,cfg)));
    Check(!File.ReadAllText(state).Contains("sensitive-fixture-key"),"Encrypted at rest");
    Check(!JsonSerializer.Serialize(store.Public()).Contains("sensitive-fixture-key"),"Redacted public settings");
    if(!OperatingSystem.IsWindows()) Check(File.GetUnixFileMode(state+".key")== (UnixFileMode.UserRead|UnixFileMode.UserWrite),"Key permissions");
    var opened=new SettingsStore(state,new()); Check(opened.Current.Settings.Providers[0].ApiKey=="sensitive-fixture-key","Decrypt on restart");
    var overrideCfg=opened.Current.Settings with { VoicePreparationMode="awake_only" };
    overrideCfg.Profiles["instant"]=overrideCfg.Profiles["instant"] with { LocalModelOverride="new:8b" };
    opened.Commit(opened.Prepare(new(opened.Current.Revision,overrideCfg)));
    var reopenedOverride=new SettingsStore(state,new());
    Check(reopenedOverride.Current.Settings.Profiles["instant"].LocalModelOverride=="new:8b" && reopenedOverride.Current.Settings.VoicePreparationMode=="awake_only","Profile override and voice prep mode persist");
    var healthJson=JsonSerializer.SerializeToElement(library.Health("fake:latest",["new:8b","missing-voice:9b"]));
    Check(!healthJson.GetProperty("activeModelMissing").GetBoolean() && healthJson.GetProperty("missingOverrideModels").EnumerateArray().Select(x=>x.GetString()).SequenceEqual(new[]{"missing-voice:9b"}),"Override model missing health detection");
    var bytes=File.ReadAllBytes(state); bytes[^1]^=1; File.WriteAllBytes(state,bytes);
    bool rejected=false; try { _=new SettingsStore(state,new()); } catch(System.Security.Cryptography.CryptographicException) { rejected=true; }
    Check(rejected,"Tampered ciphertext rejected");
    await ComparisonTests.Run(root);
    Console.WriteLine("Model library, catalog metadata, job persistence, benchmark and credential encryption tests passed.");
} finally { Directory.Delete(root,true); }

sealed class MockProvider:HttpMessageHandler {
    private bool pulled;
    public int AuthChecks;
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken ct) {
        var uri=req.RequestUri!; string body;
        if(uri.Host=="openrouter.ai") {
            if(req.Headers.Authorization?.Parameter!="test-key") throw new Exception("Missing correct key"); AuthChecks++;
            body=uri.AbsolutePath.EndsWith("/key")?"{\"data\":{}}":"{\"data\":[{\"id\":\"org/model\",\"context_length\":32768,\"pricing\":{\"prompt\":\"0.000001\",\"completion\":\"0.000002\"},\"supported_parameters\":[\"tools\"]},{\"id\":\"image-only\",\"architecture\":{\"output_modalities\":[\"image\"]}}]}";
        } else body=uri.AbsolutePath switch {
            "/api/tags"=>"{\"models\":[{\"name\":\"fake:latest\",\"size\":5000},{\"name\":\"remote:cloud\",\"size\":0}"+(pulled?",{\"name\":\"new:8b\",\"size\":6000}":"")+"]}",
            "/api/ps"=>"{\"models\":[{\"name\":\"fake:latest\",\"size\":5000,\"size_vram\":4000}]}",
            "/api/show"=>"{\"capabilities\":[\"completion\",\"tools\"],\"details\":{\"parameter_size\":\"8B\",\"quantization_level\":\"Q4\"},\"model_info\":{\"arch.context_length\":8192}}",
            "/api/pull"=>Pull(),
            "/api/generate"=>"{\"done\":true,\"response\":\"1,2,3\",\"eval_count\":10,\"eval_duration\":500000000,\"load_duration\":10000000,\"prompt_eval_duration\":20000000}",
            _=>throw new Exception("Unexpected mock request")};
        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK){Content=new StringContent(body,Encoding.UTF8,"application/json")});
    }
    private string Pull(){pulled=true;return "{\"status\":\"pulling\",\"completed\":100,\"total\":100}\n{\"status\":\"success\"}\n";}
}
