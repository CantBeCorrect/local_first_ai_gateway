using LocalFirstAiGateway.Management;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

internal static class SharingTest
{
    const string Tag = "example/demo:demo-Q4_K_M.gguf";
    static void Check(bool success,string message) {
        if (!success) throw new Exception(message);
    }

    sealed class Ollama(string root,string digest) : HttpMessageHandler {
        public int Creates,Calls;
        public bool Offline,Occupied;
        public string Blob => Path.Combine(root,"blobs","sha256-"+digest);
        public string Manifest => Path.Combine(root,"manifests-v2","ollama.com","example","demo","demo-Q4_K_M.gguf");
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken ct) {
            Calls++;
            Check(req.Headers.Authorization==null && req.RequestUri!.Host=="127.0.0.1" &&
                req.RequestUri.Port==11434 && req.Method==HttpMethod.Post,"Wrong Ollama destination or leaked credentials");
            var body=await req.Content!.ReadFromJsonAsync<JsonObject>(ct);
            Check(body!["model"]!.ToString()==Tag,"Incorrect shared name");
            if (Offline) return new(HttpStatusCode.ServiceUnavailable);
            if (req.RequestUri!.AbsolutePath=="/api/show")
                return new(Occupied || File.Exists(Manifest) ? HttpStatusCode.OK : HttpStatusCode.NotFound);
            Check(req.RequestUri.AbsolutePath=="/api/create" && !Occupied && !File.Exists(Manifest),"Overwriting an Ollama tag");
            Check(body.Count==3 && body["files"]!["model.gguf"]!.ToString()=="sha256:"+digest &&
                body["stream"]!.GetValue<bool>()==false,"Expected only a digest reference");
            Check(File.Exists(Blob) && Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(Blob)))==digest,"Incorrect linked blob");
            Creates++;
            Directory.CreateDirectory(Path.GetDirectoryName(Manifest)!);
            File.WriteAllText(Manifest,new JsonObject {["layers"]=new JsonArray(new JsonObject {
                ["mediaType"]="application/vnd.ollama.image.model",["digest"]="sha256:"+digest
            })}.ToJsonString());
            return new(HttpStatusCode.OK){Content=JsonContent.Create(new {status="success"})};
        }
    }

    public static async Task Run(string root,string binary,string fixture) {
        var current=new RuntimeSettings {NativeLlamaEnabled=true,LocalModel=Tag};
        var next=current with {NativeLlamaEnabled=false};
        Check(BackendModels.Restore(new(0,current),next,[Tag],[Tag]).LocalModel=="","Implicitly selected conflicting weights");
        Check(BackendModels.Restore(new(0,current),next,[Tag],[]).LocalModel==Tag,"Failed to carry shared weights");
        var saved=new SettingsDocument(0,current){InactiveModels=BackendModels.Capture(next)};
        Check(BackendModels.Restore(saved,next,[Tag],[Tag]).LocalModel==Tag,"Lost an explicit Ollama choice");

        string dir=Directory.CreateDirectory(Path.Combine(root,"sharing")).FullName;
        var weights=File.ReadAllBytes(fixture);
        string digest=Convert.ToHexStringLower(SHA256.HashData(weights));
        var hub=new StandaloneTest.Hub(weights,digest);
        var ollama=new Ollama(dir,digest);
        bool managed=true;
        var sharing=new OllamaSharing(dir,IPAddress.Loopback,()=>managed,_=>{},ollama);
        var key=SHA256.HashData(Encoding.UTF8.GetBytes("lfag-native-v1|"+Guid.NewGuid()));
        var verifier=Path.Combine(dir,"native.key");
        File.WriteAllBytes(verifier,SHA256.HashData(key));
        await using var native=await NativeDesktop.StartAsync(IPAddress.Loopback,11437,dir,Path.GetFullPath(binary),verifier,hub,sharing);
        using var client=new HttpClient(new SocketsHttpHandler{UseProxy=false}) {BaseAddress=new("http://127.0.0.1:11437/")};
        using (var unauthorized=await client.PostAsync("native/share",null))
            Check(unauthorized.StatusCode==HttpStatusCode.Unauthorized,"Unauthenticated sharing");
        client.DefaultRequestHeaders.Authorization=new AuthenticationHeaderValue("Bearer",Convert.ToBase64String(key));

        async Task Pull() {
            using var response=await client.PostAsJsonAsync("api/pull",new {model=Tag});
            Check(response.IsSuccessStatusCode && (await response.Content.ReadAsStringAsync()).Contains("success"),"Native pull failed");
        }
        async Task<string?> State() {
            var json=await client.GetFromJsonAsync<JsonObject>("api/tags");
            return json!["models"]!.AsArray().Single(m=>m!["name"]!.ToString()==Tag)!["ollamaShare"]?.ToString();
        }
        async Task Delete() {
            using var request=new HttpRequestMessage(HttpMethod.Delete,"api/delete"){Content=JsonContent.Create(new {model=Tag})};
            using var response=await client.SendAsync(request);
            response.EnsureSuccessStatusCode();
        }

        await Pull();
        var file=Directory.GetFiles(Path.Combine(dir,"native-gguf"),"*.gguf").Single();
        Check(ollama.Creates==1 && await State()=="shared","Native pull did not register the downloaded model");
        async Task<string?> BenchmarkDigest() {
            using var response=await client.PostAsJsonAsync("native/benchmark",new {model=Tag});
            response.EnsureSuccessStatusCode();
            var state=await response.Content.ReadFromJsonAsync<JsonObject>();
            Check(state!=null && state["loaded"]==null,"Benchmark inspection loaded a model");
            return (string?)state!["digest"];
        }
        Check(await BenchmarkDigest()==Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(ollama.Manifest))),"Wrong benchmark manifest");
        managed=false;
        Check(await BenchmarkDigest()==null,"Allowed comparison with unmanaged Ollama");
        managed=true;
        // On this disposable fixture prove both names point at the same bytes.
        using (var stream=File.OpenWrite(file)) { stream.Position=weights.Length-1; stream.WriteByte((byte)~weights[^1]); }
        Check(File.ReadAllBytes(ollama.Blob)[^1]!=(byte)weights[^1],"Copied the model instead of linking");
        using (var stream=File.OpenWrite(file)) { stream.Position=weights.Length-1; stream.WriteByte(weights[^1]); }
        await native.ShareExisting();
        Check(ollama.Creates==1,"Duplicate registration");
        File.Delete(ollama.Manifest);
        File.Delete(ollama.Blob);
        await native.ShareExisting();
        Check(ollama.Creates==1 && await State()=="unlinked" && File.Exists(file),"Recreated deleted Ollama tag or removed native weights");
        await Delete();

        // Simulate an existing download from a desktop without a managed listener.
        managed=false;
        int calls=ollama.Calls;
        await Pull();
        Check(ollama.Calls==calls && File.Exists(file),"Unmanaged Ollama was contacted");
        managed=true;
        ollama.Offline=true;
        await native.ShareExisting();
        Check(await State()=="failed" && File.Exists(file),"Ollama outage affected native storage");
        ollama.Offline=false;
        ollama.Occupied=true;
        await native.ShareExisting();
        Check(ollama.Creates==1 && !File.Exists(ollama.Blob) && await State()=="conflict","Changed another Ollama model");
        ollama.Occupied=false;
        File.WriteAllBytes(ollama.Blob,"other"u8.ToArray());
        await native.ShareExisting();
        Check(ollama.Creates==1 && File.ReadAllText(ollama.Blob)=="other","Overwrote invalid existing blob");
        File.Delete(ollama.Blob);
        using (var stream=File.OpenWrite(file)) { stream.Position=weights.Length-1; stream.WriteByte((byte)~weights[^1]); }
        await native.ShareExisting();
        Check(ollama.Creates==1 && !File.Exists(ollama.Blob),"Skipped verification on migration");
        File.WriteAllBytes(file,weights);
        using (var sync=await client.PostAsync("native/share",null)) sync.EnsureSuccessStatusCode();
        Check(ollama.Creates==2 && await State()=="shared","Failed to share an existing download");
        await Delete();
        Check(!File.Exists(file) && File.Exists(ollama.Blob) && File.Exists(ollama.Manifest) && await State()==null,
            "Native delete damaged the read-only Ollama import");
        Console.WriteLine("Dual-backend GGUF sharing, hard links, collisions, recovery and independent deletion passed.");
    }
}
