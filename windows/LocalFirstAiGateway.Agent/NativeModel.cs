using System.Security.Cryptography;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

internal sealed record NativeModel(string Tag, string FileName, string Digest, long Size, string Source="ollama_import")
{
    // Current Windows Ollama uses regular files under manifests-v2. Prefer
    // them to older tags and never follow a link out of the selected library.
    internal static readonly (string Directory, string Registry)[] Layouts = [
        ("manifests-v2","ollama.com"), ("manifests","registry.ollama.ai"), ("manifests","ollama.com")
    ];

    public static NativeModel Resolve(string root, string model)
    {
        static string Child(string dir, string part) {
            var path = Path.Combine(dir, part);
            if (File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
            return path;
        }
        // Never accept client paths, URLs, registry hosts or alternate streams.
        if (model.Length > 256 || !Regex.IsMatch(model, @"\A(?:[\w-][\w.-]*/)?[\w-][\w.-]*(?::[\w-][\w.-]*)?\z",
                RegexOptions.ECMAScript)) throw new InvalidDataException();
        var parts = model.Split(':');
        var name = parts[0].Split('/');
        var tag = parts.Length == 2 ? parts[1] : "latest";
        string Blob(string? id) {
            if (id is null || !Regex.IsMatch(id, @"\Asha256:[a-f0-9]{64}\z")) throw new InvalidDataException();
            return Child(Child(root,"blobs"),id.Replace(':','-'));
        }
        static byte[] ReadManifest(string path) {
            if (new FileInfo(path).Length > 1024*1024) throw new InvalidDataException();
            return File.ReadAllBytes(path);
        }
        byte[]? manifest = null;
        foreach (var (directory,registry) in Layouts) {
            try {
                var dir = Child(Child(root,directory),registry);
                var path = Child(Child(Child(dir, name.Length == 2 ? name[0] : "library"), name[^1]), tag);
                manifest = ReadManifest(path);
                break;
            } catch (Exception ex) when (ex is FileNotFoundException or DirectoryNotFoundException) {}
        }
        if (manifest is null) throw new FileNotFoundException();
        var doc = JsonNode.Parse(manifest);
        if (doc?["manifests"] is JsonArray variants) {
            var selected = variants.OfType<JsonObject>().FirstOrDefault(v => v["runner"]?.ToString() == "llamacpp")
                ?? variants.OfType<JsonObject>().FirstOrDefault(v => v["runner"]?.ToString() == "ggml")
                ?? throw new InvalidDataException();
            if (selected["digest"]?.GetValue<string>() is string id) {
                var child = ReadManifest(Blob(id));
                if ("sha256:"+Convert.ToHexStringLower(SHA256.HashData(child)) != id) throw new InvalidDataException();
                doc = JsonNode.Parse(child);
            } else doc = selected;
        }
        var layers = doc?["layers"] as JsonArray ?? throw new InvalidDataException();
        string? digest = null;
        foreach (var layer in layers) {
            switch (layer?["mediaType"]?.GetValue<string>()) {
                case "application/vnd.ollama.image.model":
                    if (digest is not null) throw new InvalidDataException();
                    digest = layer["digest"]?.GetValue<string>();
                    break;
                case "application/vnd.ollama.image.adapter":
                case "application/vnd.ollama.image.system":
                case "application/vnd.ollama.image.messages":
                    throw new InvalidDataException();
            }
        }
        var blob = Blob(digest);
        using var file = File.OpenRead(blob);
        Span<byte> magic = stackalloc byte[4];
        file.ReadExactly(magic);
        if (!magic.SequenceEqual("GGUF"u8)) throw new InvalidDataException();
        return new(parts[0]+":"+tag, blob, Convert.ToHexStringLower(SHA256.HashData(manifest)), file.Length);
    }
}
