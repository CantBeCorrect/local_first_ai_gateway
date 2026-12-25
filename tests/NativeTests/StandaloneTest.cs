using LocalFirstAiGateway.Management;
using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;

internal static class StandaloneTest
{
    const string Tag="example/demo:demo-Q4_K_M.gguf";
    static void Check(bool success,string message) {
        if (!success) throw new Exception(message);
    }

    internal sealed class Hub(byte[] weights,string digest) : HttpMessageHandler {
        public bool Resumed, Corrupt, UnsafeRedirect;
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage req,CancellationToken ct) {
            var uri=req.RequestUri!;
            Check(req.Headers.Authorization==null,"Credential forwarded to Hub");
            Check(uri.Host=="huggingface.co","Redirect escaped trusted host");
            var result=new HttpResponseMessage(HttpStatusCode.OK);
            if(uri.AbsolutePath=="/api/models") result.Content=JsonContent.Create(new[]{new {id="example/demo",gated=false}});
            else if(uri.AbsolutePath=="/api/models/example/demo") {
                var files=new[]{"demo-Q4_K_M.gguf","split-00001-of-00002.gguf","../invalid.gguf","file.py","mmproj.gguf"};
                result.Content=JsonContent.Create(new {sha=new string('a',40),siblings=files.Select(name=>
                    new {rfilename=name,lfs=new {sha256=digest,size=weights.Length}})});
            } else if (UnsafeRedirect) {
                result.StatusCode=HttpStatusCode.Redirect;
                result.Headers.Location=new Uri("https://example.org/weights");
            } else {
                Check(uri.AbsolutePath.Contains("/resolve/"+new string('a',40)+"/"),"Unpinned file request");
                int offset=(int)(req.Headers.Range?.Ranges.First().From ?? 0);
                var data=weights[offset..];
                if (Corrupt) data[^1]^=1;
                result.Content=new ByteArrayContent(data);
                if (offset>0) {
                    Resumed=true;
                    result.StatusCode=HttpStatusCode.PartialContent;
                    result.Content.Headers.ContentRange=new ContentRangeHeaderValue(offset,weights.Length-1,weights.Length);
                }
            }
            return Task.FromResult(result);
        }
    }

    public static async Task Run(string root,string binary,string fixture) {
        var weights=File.ReadAllBytes(fixture);
        string digest=Convert.ToHexStringLower(SHA256.HashData(weights));
        var hub=new Hub(weights,digest);
        var dir=Directory.CreateDirectory(Path.Combine(root,"empty")).FullName;
        string saved=Path.Combine(root,"migration.json");
        var dual=new SettingsStore(saved,new RuntimeSettings());
        dual.Commit(dual.Prepare(dual.Current));
        var standalone=new SettingsStore(saved,new RuntimeSettings(),nativeOnly:true);
        Check(standalone.Current.Settings.NativeLlamaEnabled,"Saved dual-mode switch disabled standalone backend");
        try { standalone.Prepare(dual.Current); throw new Exception("Standalone mode allowed unauthenticated Ollama dispatch"); }
        catch(SettingsException) {}
        var storage=Directory.CreateDirectory(Path.Combine(dir,"native-gguf")).FullName;
        string partial=Path.Combine(storage,digest+".part");
        using (var http=new HttpClient(hub,false)) {
            Check((await HuggingFace.Search(http,"demo",default)).Single()=="example/demo","Hub search");
            var file=(await HuggingFace.Files(http,"example/demo",default)).Single();
            Check(file.Tag==Tag,"Unsafe or split file in results");
            hub.UnsafeRedirect=true;
            try { await HuggingFace.Download(http,file,partial,_=>Task.CompletedTask,default); throw new Exception("Unsafe redirect accepted"); }
            catch(HttpRequestException) {}
            hub.UnsafeRedirect=false; hub.Corrupt=true;
            try { await HuggingFace.Download(http,file,partial,_=>Task.CompletedTask,default); throw new Exception("Checksum ignored"); }
            catch(InvalidDataException) {}
            Check(!File.Exists(partial),"Corrupt fixture retained");
            hub.Corrupt=false;
        }
        File.WriteAllBytes(partial,weights[..1234]);
        var token=Guid.NewGuid().ToString();
        var key=SHA256.HashData(Encoding.UTF8.GetBytes("lfag-native-v1|"+token));
        var verifier=Path.Combine(dir,"native.key");
        File.WriteAllBytes(verifier,SHA256.HashData(key));
        await using var native=await NativeDesktop.StartAsync(IPAddress.Loopback,11437,dir,Path.GetFullPath(binary),verifier,hub);
        using var port=new TcpListener(IPAddress.Loopback,0);
        port.Start();
        var url="http://127.0.0.1:"+((IPEndPoint)port.LocalEndpoint).Port;
        port.Stop();
        var admin=Guid.NewGuid().ToString();
        var start=new ProcessStartInfo("dotnet") {
            ArgumentList={typeof(RuntimeSettings).Assembly.Location},WorkingDirectory=dir,UseShellExecute=false,
            Environment={
                ["Urls"]=url,["Gateway__Upstream"]="http://127.0.0.1:11437/",
                ["Gateway__Mac"]="02:00:00:00:00:01",["Gateway__Broadcast"]="127.0.0.1",
                ["Gateway__CacheDirectory"]=Path.Combine(dir,"cache"),["Gateway__WakeEnabled"]="false",
                ["Management__StateFile"]=Path.Combine(dir,"settings.json"),["Management__Token"]=admin,
                ["Routing__NativeLlamaContextTokens"]="1024",["Routing__NativeLlamaGpuLayers"]="0",
                ["Routing__NativeLlamaThreads"]="1",["PowerAgent__Token"]=token,["Logging__LogLevel__Default"]="Warning"
            }
        };
        using var process=Process.Start(start)!;
        try {
            using var client=new HttpClient(new SocketsHttpHandler{UseProxy=false}) {BaseAddress=new(url),Timeout=TimeSpan.FromSeconds(30)};
            async Task<JsonNode> Call(string path,object? body=null) {
                using var req=new HttpRequestMessage(body==null?HttpMethod.Get:HttpMethod.Post,path);
                if (body!=null) req.Content=JsonContent.Create(body);
                if (path.StartsWith("gateway/")) req.Headers.Authorization=new AuthenticationHeaderValue("Bearer",admin);
                using var res=await client.SendAsync(req);
                var text=await res.Content.ReadAsStringAsync();
                Check(res.IsSuccessStatusCode,path+" "+text);
                return JsonNode.Parse(text)!;
            }
            for(int i=0;i<100;i++) {
                if(process.HasExited) throw new Exception("Standalone gateway failed to start");
                try { using var res=await client.GetAsync("health"); if(res.IsSuccessStatusCode) break; }
                catch(HttpRequestException) {}
                await Task.Delay(100);
            }
            const string models="gateway/manage/models";
            var initial=await Call(models);
            Check((bool)initial["online"]! && (bool)initial["nativeLlamaEnabled"]! && initial["local"]!.AsArray().Count==0,"Empty native startup");
            async Task Job(string kind,string tag) {
                await Call(models+"/job",new {kind,model=tag,confirm=true});
                for (int i=0;i<150;i++) {
                    var item=(await Call(models))["jobs"]![0]!;
                    var state=item["state"]!.ToString();
                    if(state=="completed") return;
                    if(state is not ("running" or "waiting_for_desktop")) throw new Exception(item.ToJsonString());
                    await Task.Delay(100);
                }
                throw new Exception("Model job timed out");
            }
            await Job("select",Tag);
            Check(hub.Resumed && !File.Exists(partial),"Did not resume and publish");
            Check((await Call("api/tags"))["models"]!.AsArray().Any(m=>m!["name"]!.ToString()==Tag),"Missing tag");
            Check((await Call("v1/models"))["data"]!.AsArray().Any(m=>m!["id"]!.ToString()==Tag),"Missing OpenAI entry");
            var info=await Call("api/show",new {model=Tag});
            Check((int)info["model_info"]!["llama.context_length"]! == 4096 && info["capabilities"]!.ToString().Contains("tools"),"GGUF inspection");
            var reply=await Call("api/chat",new {model="gateway-private:latest",stream=false,messages=new[]{new {role="user",content="Hi"}},options=new {num_predict=3}});
            Check((bool)reply["done"]!,"Standalone inference");
            var embed=await Call("api/embed",new {model=Tag,input=new[]{"one","two"}});
            Check(embed["embeddings"]!.AsArray().Count==2,"Batch embedding");
            Check((await Call("api/embeddings",new {model=Tag,prompt="one"}))["embedding"]!.AsArray().Count==64,"Legacy embedding");
            Check((await Call("v1/embeddings",new {model=Tag,input="one"}))["data"]![0]!["embedding"]!.AsArray().Count==64,"OpenAI embedding");
            File.Copy(fixture,Path.Combine(dir,"imported.gguf"));
            await Job("select","imported");
            await Call("api/generate",new {model=Tag,prompt="",keep_alive=0,stream=false});
            await Job("delete",Tag);
            Check(File.Exists(Path.Combine(dir,"imported.gguf")) && !Directory.EnumerateFiles(storage,"*.gguf").Any(),"Managed deletion crossed library boundary");
            Console.WriteLine("Standalone startup, verified Hub pull, import, selection, metadata, inference, embeddings and deletion passed.");
        } finally {
            if(!process.HasExited) process.Kill(true);
            await process.WaitForExitAsync();
        }
    }
}
