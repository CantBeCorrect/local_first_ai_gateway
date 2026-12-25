using System.Security.Cryptography;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

internal sealed record NativeModel(string Tag, string FileName, string Digest, long Size, string Source="ollama_import")
{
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
        var dir = Child(Child(root,"manifests"),"registry.ollama.ai");
        var path = Child(Child(Child(dir, name.Length == 2 ? name[0] : "library"), name[^1]), tag);
        if (new FileInfo(path).Length > 1024*1024) throw new InvalidDataException();
        var manifest = File.ReadAllBytes(path);
        var layers = JsonNode.Parse(manifest)?["layers"] as JsonArray ?? throw new InvalidDataException();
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
        if (digest is null || !Regex.IsMatch(digest, @"\Asha256:[a-f0-9]{64}\z")) throw new InvalidDataException();
        var blob = Child(Child(root,"blobs"),digest.Replace(':','-'));
        using var file = File.OpenRead(blob);
        Span<byte> magic = stackalloc byte[4];
        file.ReadExactly(magic);
        if (!magic.SequenceEqual("GGUF"u8)) throw new InvalidDataException();
        return new(parts[0]+":"+tag, blob, Convert.ToHexStringLower(SHA256.HashData(manifest)), file.Length);
    }
}
