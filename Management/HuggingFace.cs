using System.Net;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace LocalFirstAiGateway.Management;

// Shared by the gateway (public catalog) and the restricted Windows service
// (verified downloads). Every request is constructed from a repository ID.
// No client URL, bearer token or executable repository code is accepted.
public static class HuggingFace
{
    public sealed record Variant(string Tag, string Revision, long Size, string Digest);
    const string Hub = "https://huggingface.co";
    static bool Repository(string id) => id.Length is > 2 and <= 160 && !id.Contains("..") &&
        Regex.IsMatch(id, @"\A[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*\z");

    public static bool Valid(string tag) {
        var parts=tag.Split(':');
        return tag.Length<=200 && parts.Length==2 && Repository(parts[0]) &&
            Regex.IsMatch(parts[1],@"\A[A-Za-z0-9][A-Za-z0-9_.-]*\.gguf\z",RegexOptions.IgnoreCase) &&
            !parts[1].Contains("..") && !parts[1].StartsWith("mmproj",StringComparison.OrdinalIgnoreCase) &&
            !Regex.IsMatch(parts[1],@"-\d{5}-of-\d{5}\.gguf\z",RegexOptions.IgnoreCase);
    }

    static async Task<JsonNode> Read(HttpClient client,string path,CancellationToken ct) {
        using var limit=CancellationTokenSource.CreateLinkedTokenSource(ct);
        limit.CancelAfter(TimeSpan.FromSeconds(15));
        using var response=await client.GetAsync(Hub+path,HttpCompletionOption.ResponseHeadersRead,limit.Token);
        response.EnsureSuccessStatusCode();
        await response.Content.LoadIntoBufferAsync(8*1024*1024,limit.Token);
        return JsonNode.Parse(await response.Content.ReadAsByteArrayAsync(limit.Token)) ?? throw new JsonException();
    }

    public static async Task<string[]> Search(HttpClient client,string query,CancellationToken ct) {
        if (query.Length>100) throw new HttpRequestException("Search term is too long.");
        var doc=await Read(client,"/api/models?filter=gguf&limit=80&sort=downloads&direction=-1&search="+Uri.EscapeDataString(query),ct);
        return doc.AsArray().OfType<JsonObject>().Where(m=>m["private"]?.ToString()!="true" &&
            (m["gated"] is null || m["gated"]!.GetValueKind()==JsonValueKind.False))
            .Select(m=>m["id"]?.ToString() ?? "").Where(Repository).ToArray();
    }

    public static async Task<Variant[]> Files(HttpClient client,string id,CancellationToken ct) {
        if (!Repository(id)) throw new HttpRequestException("Expected owner/repository.");
        var doc=await Read(client,"/api/models/"+id+"?blobs=true",ct);
        var revision=doc["sha"]?.ToString() ?? "";
        if (!Regex.IsMatch(revision,@"\A[a-f0-9]{40}\z") || doc["siblings"] is not JsonArray files)
            throw new HttpRequestException("Missing pinned repository metadata.");
        var result=new List<Variant>();
        foreach (var file in files.OfType<JsonObject>()) {
            var tag=id+":"+file["rfilename"];
            if (!Valid(tag) || file["lfs"] is not JsonObject lfs) continue;
            var digest=lfs["sha256"]?.ToString() ?? "";
            if (!Regex.IsMatch(digest,@"\A[a-f0-9]{64}\z") || lfs["size"] is not JsonValue sv ||
                !sv.TryGetValue<long>(out var size) || size is < 4 or > 2_000_000_000_000L) continue;
            result.Add(new(tag,revision,size,digest));
        }
        return result.ToArray();
    }

    public static async Task<Variant> Resolve(HttpClient client,string tag,CancellationToken ct) {
        if (!Valid(tag)) throw new HttpRequestException("Expected owner/repository:filename.gguf.");
        return (await Files(client,tag.Split(':')[0],ct)).FirstOrDefault(f=>f.Tag==tag)
            ?? throw new HttpRequestException("No matching single-file GGUF with a SHA-256 digest.");
    }

    // Callers supply a no-redirect client. Only follow HTTPS redirects to the
    // Hub and its download CDN, including the Xet bridge.
    static async Task<HttpResponseMessage> Open(HttpClient client,Variant file,long offset,CancellationToken ct) {
        var parts=file.Tag.Split(':');
        var url=new Uri($"{Hub}/{parts[0]}/resolve/{file.Revision}/{parts[1]}");
        for (int i=0;i<6;i++) {
            if (url.Scheme!="https" || !url.IsDefaultPort || url.UserInfo.Length!=0 ||
                !(url.Host=="huggingface.co" || url.Host.EndsWith(".huggingface.co",StringComparison.Ordinal) ||
                  url.Host.EndsWith(".hf.co",StringComparison.Ordinal))) throw new HttpRequestException("Untrusted download location.");
            using var req=new HttpRequestMessage(HttpMethod.Get,url);
            if (offset>0) req.Headers.Range=new RangeHeaderValue(offset,null);
            var response=await client.SendAsync(req,HttpCompletionOption.ResponseHeadersRead,ct);
            if ((int)response.StatusCode is <300 or >=400) return response;
            using (response) url=new Uri(url,response.Headers.Location ?? throw new HttpRequestException("Missing location."));
        }
        throw new HttpRequestException("Too many download redirects.");
    }

    public static async Task Download(HttpClient client,Variant file,string partial,Func<long,Task> progress,CancellationToken ct) {
        var info=new FileInfo(partial);
        if (info.Exists && info.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
        long offset=info.Exists ? info.Length : 0;
        if (offset>file.Size) throw new InvalidDataException();
        var drive=new DriveInfo(Path.GetPathRoot(partial)!);
        if (file.Size-offset>drive.AvailableFreeSpace) throw new IOException("Insufficient disk space.");
        await progress(offset);
        if (offset<file.Size) {
            using var response=await Open(client,file,offset,ct);
            response.EnsureSuccessStatusCode();
            if (response.StatusCode==HttpStatusCode.OK) offset=0;
            else if (response.StatusCode!=HttpStatusCode.PartialContent || response.Content.Headers.ContentRange?.From!=offset)
                throw new HttpRequestException("Invalid download range.");
            await using var input=await response.Content.ReadAsStreamAsync(ct);
            await using var output=new FileStream(partial,offset==0 ? FileMode.Create : FileMode.Append,FileAccess.Write,FileShare.None,131072,true);
            byte[] buffer=new byte[131072];
            long last=Environment.TickCount64;
            while (true) {
                int n=await input.ReadAsync(buffer,ct);
                if (n==0) break;
                if (offset+n>file.Size) throw new InvalidDataException();
                await output.WriteAsync(buffer.AsMemory(0,n),ct);
                offset+=n;
                if (Environment.TickCount64-last>=500) { await progress(offset); last=Environment.TickCount64; }
            }
        }
        if (offset!=file.Size) throw new IOException("Incomplete GGUF download.");
        await progress(offset);
        string digest;
        await using (var stream=File.OpenRead(partial))
            digest=Convert.ToHexStringLower(await SHA256.HashDataAsync(stream,ct));
        if (digest!=file.Digest) { File.Delete(partial); throw new InvalidDataException("Model checksum mismatch."); }
    }
}
