using LocalFirstAiGateway.Management;
using System.Collections.Concurrent;
using System.Net;
using System.Net.Http.Json;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

// Only the supervisor can supply the managed local listener. The native
// credential, model paths and Hub URLs never go to Ollama.
internal sealed class OllamaSharing : IDisposable
{
    readonly HttpClient client;
    readonly string root;
    readonly Func<bool> managed;
    readonly Action<string> log;
    readonly ConcurrentDictionary<string,string> states = new(StringComparer.Ordinal);

    public OllamaSharing(string root, IPAddress address, Func<bool> managed, Action<string> log,
                         HttpMessageHandler? handler=null) {
        this.root=root;
        this.managed=managed;
        this.log=log;
        client=new HttpClient(handler ?? new SocketsHttpHandler {
            UseCookies=false, UseProxy=false, AllowAutoRedirect=false, ConnectTimeout=TimeSpan.FromSeconds(2)
        }) { BaseAddress=new UriBuilder("http",address.ToString(),11434).Uri, Timeout=TimeSpan.FromSeconds(30),
             MaxResponseContentBufferSize=1024*1024 };
    }

    public void Dispose() => client.Dispose();

    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true)]
    static extern bool CreateHardLinkW(string link, string existing, IntPtr reserved);
    [DllImport("libc", EntryPoint="link", SetLastError=true)]
    static extern int UnixLink(string existing,string link);

    // An Ollama tag may be removed independently. A completed registration is
    // remembered until the native download is removed, so it stays removed.
    static string Receipt(NativeModel model) => Path.ChangeExtension(model.FileName,"ollama");
    public static void Forget(NativeModel model) => File.Delete(Receipt(model));

    // Compare the actual manifest with Ollama's public tag digest. A matching
    // display name by itself does not establish that the models are the same.
    public string? BenchmarkManifest(NativeModel model) {
        if (!managed()) return null;
        var imported=NativeModel.Resolve(root,model.Tag);
        return (model.Source=="ollama_import" && imported.Digest==model.Digest) ||
               (model.Source=="huggingface" && Path.GetFileName(imported.FileName)=="sha256-"+model.Digest)
            ? imported.Digest : null;
    }

    public string[] BenchmarkManifests(NativeModel model) {
        if (!managed()) return [];
        var imported=NativeModel.Resolve(root,model.Tag);
        bool matches=(model.Source=="ollama_import" && imported.Digest==model.Digest) ||
                     (model.Source=="huggingface" && Path.GetFileName(imported.FileName)=="sha256-"+model.Digest);
        return matches ? NativeModel.ManifestDigests(root,model.Tag,imported.FileName) : [];
    }

    string Match(NativeModel model) {
        try {
            var imported=NativeModel.Resolve(root,model.Tag);
            return Path.GetFileName(imported.FileName)=="sha256-"+model.Digest ? "shared" : "conflict";
        } catch (FileNotFoundException) { return "unlinked"; }
        catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException or JsonException or InvalidOperationException) {
            return "conflict";
        }
    }

    public string? Status(NativeModel model) {
        if (model.Source!="huggingface") return null;
        return File.Exists(Receipt(model)) ? Match(model) : states.GetValueOrDefault(model.Tag,"pending");
    }

    static async Task Verify(string path,NativeModel model,CancellationToken ct) {
        if (File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
        await using var file=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read,131072,true);
        if (file.Length!=model.Size || Convert.ToHexStringLower(await SHA256.HashDataAsync(file,ct))!=model.Digest)
            throw new InvalidDataException();
    }

    async Task Link(NativeModel model,bool freshlyVerified,CancellationToken ct) {
        var dir=Directory.CreateDirectory(Path.Combine(root,"blobs"));
        if (dir.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
        var blob=Path.Combine(dir.FullName,"sha256-"+model.Digest);
        if (!freshlyVerified) await Verify(model.FileName,model,ct);
        ct.ThrowIfCancellationRequested();
        // Atomic create only. An existing blob must match, even on a retry.
        if (File.Exists(blob)) { await Verify(blob,model,ct); return; }
        if (!(OperatingSystem.IsWindows() ? CreateHardLinkW(blob,model.FileName,IntPtr.Zero) : UnixLink(model.FileName,blob)==0))
            throw new IOException("Unable to share the GGUF using a hard link.");
    }

    async Task<bool> Exists(string tag,CancellationToken ct) {
        using var response=await client.PostAsJsonAsync("api/show",new {model=tag},ct);
        if (response.StatusCode==HttpStatusCode.NotFound) return false;
        response.EnsureSuccessStatusCode();
        return true;
    }

    // Serialized with other model mutations by NativeDesktop. Registration is
    // optional: a failed import must never invalidate a verified native download.
    public async Task Register(NativeModel model,bool freshlyVerified,CancellationToken ct) {
        if (model.Source!="huggingface" || !HuggingFace.Valid(model.Tag) ||
            model.Digest is null || !Regex.IsMatch(model.Digest,@"\A[a-f0-9]{64}\z") || File.Exists(Receipt(model))) return;
        // Ollama limits each component to 80 characters and does not
        // accept a dotted namespace. Never silently rename a user's tag.
        var parts=model.Tag.Split('/',':');
        if (parts.Any(p=>p.Length>80) || parts[0].Contains('.')) {
            states[model.Tag]="unsupported"; return;
        }
        try {
            if (!managed()) { states[model.Tag]="pending"; return; }
            states[model.Tag]="pending";
            if (await Exists(model.Tag,ct)) {
                // A user-defined model may have custom system or adapter layers.
                // Never replace a tag, even when its visible name matches.
                if (Match(model)!="shared") {
                    states[model.Tag]="conflict"; return;
                }
            } else {
                if (Match(model)!="unlinked") { states[model.Tag]="conflict"; return; }
                await Link(model,freshlyVerified,ct);
                if (!managed()) { states[model.Tag]="pending"; return; }
                if (await Exists(model.Tag,ct)) { states[model.Tag]="conflict"; return; }
                using var result=await client.PostAsJsonAsync("api/create",new {
                    model=model.Tag,stream=false,files=new Dictionary<string,string>{{"model.gguf","sha256:"+model.Digest}}
                },ct);
                result.EnsureSuccessStatusCode();
                using var json=await result.Content.ReadFromJsonAsync<JsonDocument>(ct);
                if (json?.RootElement.GetProperty("status").GetString()!="success" || !await Exists(model.Tag,ct))
                    throw new InvalidDataException();
            }
            using var receipt=new FileStream(Receipt(model),FileMode.CreateNew,FileAccess.Write,FileShare.None);
            states.TryRemove(model.Tag,out _);
        } catch (Exception ex) when (!ct.IsCancellationRequested && ex is (HttpRequestException or IOException or
                 InvalidDataException or JsonException or UnauthorizedAccessException or InvalidOperationException or
                 KeyNotFoundException or OperationCanceledException)) {
            states[model.Tag]="failed";
            log($"Ollama sharing unavailable for {model.Tag} ({ex.GetType().Name}). Native download retained.");
        }
    }
}
