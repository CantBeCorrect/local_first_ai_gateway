using System.Security.Cryptography;
using System.Text;

namespace LocalFirstAiGateway.Management;

// A separate 0600 key protects settings-only backups. It does not protect
// against an attacker who can read the entire gateway state directory.
internal static class EncryptedSettings
{
    private static readonly byte[] Magic = Encoding.ASCII.GetBytes("LFAG-SETTINGS-AESGCM-1\n");
    public static bool IsEncrypted(byte[] data) => data.AsSpan().StartsWith(Magic);
    private static byte[] Key(string path,bool create) {
        var keyPath=path+".key";
        if(!File.Exists(keyPath)) {
            if(!create) throw new IOException("Encrypted settings key missing.");
            var bytes=RandomNumberGenerator.GetBytes(32);
            var options=new FileStreamOptions { Mode=FileMode.CreateNew,Access=FileAccess.Write,Share=FileShare.None };
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
            using(var f=new FileStream(keyPath,options)) { f.Write(bytes); f.Flush(true); }
            return bytes;
        }
        if(!OperatingSystem.IsWindows() && (File.GetUnixFileMode(keyPath)&(UnixFileMode.GroupRead|UnixFileMode.GroupWrite|UnixFileMode.GroupExecute|UnixFileMode.OtherRead|UnixFileMode.OtherWrite|UnixFileMode.OtherExecute))!=0) throw new IOException("Settings key permissions are unsafe.");
        var key=File.ReadAllBytes(keyPath); if(key.Length!=32) throw new IOException("Invalid settings encryption key."); return key;
    }
    public static byte[] Open(string path,byte[] data) {
        if(!IsEncrypted(data)) return data;
        if(data.Length<Magic.Length+28) throw new CryptographicException("Invalid encrypted settings.");
        var key=Key(path,false);
        try {
            using var aes=new AesGcm(key,16);
            var result=new byte[data.Length-Magic.Length-28];
            aes.Decrypt(data.AsSpan(Magic.Length,12),data.AsSpan(Magic.Length+28),data.AsSpan(Magic.Length+12,16),result,Magic);
            return result;
        } finally { CryptographicOperations.ZeroMemory(key); }
    }
    public static void ExportForRollback(string source,string destination) {
        var data=Open(source,File.ReadAllBytes(source));
        try {
            // Validate the document, then write a new mode-0600 file only.
            _=System.Text.Json.JsonSerializer.Deserialize<SettingsDocument>(data,SettingsStore.Json)??throw new IOException("Invalid settings document.");
            var options=new FileStreamOptions {Mode=FileMode.CreateNew,Access=FileAccess.Write,Share=FileShare.None};
            if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
            using var f=new FileStream(destination,options); f.Write(data); f.Flush(true);
        } finally { CryptographicOperations.ZeroMemory(data); }
    }
    public static byte[] Seal(string path,byte[] data) {
        var key=Key(path,true);
        try {
            using var aes=new AesGcm(key,16);
            var result=new byte[Magic.Length+28+data.Length]; Magic.CopyTo(result,0);
            RandomNumberGenerator.Fill(result.AsSpan(Magic.Length,12));
            aes.Encrypt(result.AsSpan(Magic.Length,12),data,result.AsSpan(Magic.Length+28),result.AsSpan(Magic.Length+12,16),Magic);
            return result;
        } finally { CryptographicOperations.ZeroMemory(key); }
    }
}
