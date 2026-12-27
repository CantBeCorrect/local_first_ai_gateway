using LocalFirstAiGateway.Management;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

// Managed downloads, administrator-provided GGUFs and legacy Ollama manifests
// share one read path. Only files installed by this service are deletable.
internal sealed class NativeLibraryStore(string root,string binary,HttpClient hub)
{
    readonly string storage=Path.Combine(root,"native-gguf");
    readonly SemaphoreSlim inspecting=new(1,1);
    readonly Dictionary<NativeModel,JsonObject> metadata=new();
    static readonly EnumerationOptions Safe=new() { AttributesToSkip=FileAttributes.ReparsePoint,IgnoreInaccessible=true };
    static string Key(string value) => Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(value)));
    static void Check(string path) {
        if (File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
    }
    static void CheckFile(string path) {
        Check(path);
        using var input=File.OpenRead(path);
        Span<byte> magic=stackalloc byte[4];
        input.ReadExactly(magic);
        if (!magic.SequenceEqual("GGUF"u8)) throw new InvalidDataException();
    }

    NativeModel Downloaded(string path) {
        Check(storage);
        Check(path);
        if (new FileInfo(path).Length>4096) throw new InvalidDataException();
        var file=JsonSerializer.Deserialize<HuggingFace.Variant>(File.ReadAllBytes(path)) ?? throw new InvalidDataException();
        if (!HuggingFace.Valid(file.Tag) || path!=Manifest(file.Tag)) throw new InvalidDataException();
        var weights=Path.ChangeExtension(path,"gguf");
        CheckFile(weights);
        if (new FileInfo(weights).Length!=file.Size) throw new InvalidDataException();
        return new(file.Tag,weights,file.Digest,file.Size,"huggingface");
    }

    string Manifest(string tag) => Path.Combine(storage,Key(tag)+".json");

    static NativeModel Local(string path) {
        CheckFile(path);
        var info=new FileInfo(path);
        var name=Path.GetFileNameWithoutExtension(path);
        if (!Regex.IsMatch(name,@"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,179}\z") || name.Contains("..") ||
            name.StartsWith("gateway-",StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
        // An imported file has no published hash. Use a change identifier for
        // cache invalidation without hashing gigabytes on every inventory poll.
        return new(name+":latest",path,Key($"{name}|{info.Length}|{info.LastWriteTimeUtc.Ticks}"),info.Length,"local_gguf");
    }

    public NativeModel Find(string name) {
        if (HuggingFace.Valid(name) && File.Exists(Manifest(name))) return Downloaded(Manifest(name));
        var tag=name.Contains(':') ? name : name+":latest";
        if (tag.EndsWith(":latest",StringComparison.OrdinalIgnoreCase))
            foreach (var path in Directory.EnumerateFiles(root,"*.gguf",Safe))
                if (string.Equals(Path.GetFileNameWithoutExtension(path),tag[..^7],StringComparison.OrdinalIgnoreCase)) return Local(path);
        return NativeModel.Resolve(root,name);
    }

    IEnumerable<string> Imports(string directory,string host) {
        var manifests=Path.Combine(root,directory);
        var registry=Path.Combine(manifests,host);
        if (!Directory.Exists(registry)) yield break;
        Check(manifests);
        Check(registry);
        foreach (var owner in Directory.EnumerateDirectories(registry,"*",Safe))
            foreach (var model in Directory.EnumerateDirectories(owner,"*",Safe))
                foreach (var file in Directory.EnumerateFiles(model,"*",Safe)) {
                    var prefix=Path.GetFileName(owner)=="library" ? "" : Path.GetFileName(owner)+"/";
                    yield return prefix+Path.GetFileName(model)+":"+Path.GetFileName(file);
                }
    }

    public NativeModel[] List() {
        var result=new Dictionary<string,NativeModel>(StringComparer.OrdinalIgnoreCase);
        void Add(Func<NativeModel> read) {
            try { var m=read(); result.TryAdd(m.Tag,m); }
            catch(Exception e) when (e is IOException or InvalidDataException or UnauthorizedAccessException or JsonException or InvalidOperationException) {}
        }
        if (Directory.Exists(storage)) {
            Check(storage);
            foreach (var path in Directory.EnumerateFiles(storage,"*.json",Safe)) Add(()=>Downloaded(path));
        }
        foreach (var path in Directory.EnumerateFiles(root,"*.gguf",Safe)) Add(()=>Local(path));
        foreach (var (directory,host) in NativeModel.Layouts)
            foreach (var name in Imports(directory,host))
                if (!result.ContainsKey(name)) Add(()=>NativeModel.Resolve(root,name));
        return result.Values.OrderBy(m=>m.Tag).ToArray();
    }

    public static object Details(NativeModel model,JsonObject? info=null) {
        string quant=Regex.Match(model.Tag,@"(?i)(?:IQ|Q|BF|F)\d[0-9A-Z_]*(?=\.gguf$)").Value;
        return new {format="gguf",family=info?["architecture"]?.ToString() ?? "",parameter_size=info?["parameters"]?.ToString() ?? "",
            quantization_level=quant.ToUpperInvariant()};
    }

    public async Task<JsonObject> Inspect(NativeModel model,CancellationToken ct) {
        await inspecting.WaitAsync(ct);
        try {
            if (metadata.TryGetValue(model,out var cached)) return cached;
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(TimeSpan.FromSeconds(30));
            using var child=Process.Start(new ProcessStartInfo(binary) {
                UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=Path.GetDirectoryName(binary)!,
                ArgumentList={"--inspect",model.FileName},RedirectStandardOutput=true,RedirectStandardError=true,
                StandardOutputEncoding=Encoding.UTF8
            }) ?? throw new IOException();
            child.BeginErrorReadLine();
            using var cancel=timeout.Token.Register(()=> {
                try { if (!child.HasExited) child.Kill(); } catch (Exception e) when (e is InvalidOperationException or System.ComponentModel.Win32Exception) {}
            });
            var output=await child.StandardOutput.ReadToEndAsync(timeout.Token);
            await child.WaitForExitAsync(timeout.Token);
            if (child.ExitCode!=0 || output.Length>1024*1024 || JsonNode.Parse(output) is not JsonObject info)
                throw new InvalidDataException("Unable to read GGUF metadata.");
            if (metadata.Count>=128) metadata.Clear();
            if (model.Source!="staging") metadata[model]=info;
            return info;
        } finally { inspecting.Release(); }
    }

    public async Task<object> Show(string name,CancellationToken ct) {
        var model=Find(name);
        var info=await Inspect(model,ct);
        string arch=info["architecture"]!.ToString();
        var capabilities=new List<string>();
        if (info["completion"]!.GetValue<bool>()) capabilities.Add("completion");
        if (info["tools"]!.GetValue<bool>()) capabilities.Add("tools");
        if (info["pooled"]!.GetValue<bool>() || capabilities.Count==0) capabilities.Add("embedding");
        var modelInfo=new Dictionary<string,object?> {["general.architecture"]=arch,
            [arch+".context_length"]=info["context"],[arch+".embedding_length"]=info["dimension"]};
        if (info["expert_count"]?.GetValue<long>() is long ec && ec>0) modelInfo[arch+".expert_count"]=ec;
        if (info["expert_used_count"]?.GetValue<long>() is long euc && euc>0) modelInfo[arch+".expert_used_count"]=euc;
        return new {details=Details(model,info),template=info["template"],capabilities,model_info=modelInfo};
    }

    public async Task<bool> Pull(string tag,Func<long,long,Task> progress,CancellationToken ct) {
        if (!HuggingFace.Valid(tag)) throw new InvalidDataException();
        Directory.CreateDirectory(storage);
        Check(storage);
        string manifest=Manifest(tag);
        if (File.Exists(manifest)) { _=Downloaded(manifest); return false; }
        var file=await HuggingFace.Resolve(hub,tag,ct);
        var partial=Path.Combine(storage,file.Digest+".part");
        await HuggingFace.Download(hub,file,partial,n=>progress(n,file.Size),ct);
        CheckFile(partial);
        await Inspect(new(tag,partial,file.Digest,file.Size,"staging"),ct);
        ct.ThrowIfCancellationRequested();
        string tmp=manifest+"."+Guid.NewGuid().ToString("N");
        try {
            File.WriteAllBytes(tmp,JsonSerializer.SerializeToUtf8Bytes(file));
            File.Move(partial,Path.ChangeExtension(manifest,"gguf"),true);
            File.Move(tmp,manifest);
            return true;
        } finally { File.Delete(tmp); }
    }

    public void Delete(string tag) {
        var model=Downloaded(Manifest(tag));
        OllamaSharing.Forget(model);
        File.Delete(model.FileName);
        File.Delete(Manifest(tag));
    }
}
