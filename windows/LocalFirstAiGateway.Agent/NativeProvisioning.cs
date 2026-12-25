using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;

// Runs in the power agent. Older signed updaters copy the whole agent tree
// but invoke their previous upgrade script, so provision on first start too.
internal static class NativeProvisioning
{
    internal static readonly string Binary = Path.Combine(AppContext.BaseDirectory, "native", "lfag-native.exe");
    internal static readonly string KeyFile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
        "LocalFirstAiGatewayOllama", "native.key");

    public static void Ensure(AgentConfig cfg, Action<string> log)
    {
        if (!File.Exists(Binary)) return;
        try {
            // The restricted service only needs a verifier for this endpoint.
            var key = SHA256.HashData(Encoding.UTF8.GetBytes("lfag-native-v1|" + cfg.Token));
            var verifier = SHA256.HashData(key);
            if (!File.Exists(KeyFile) || !File.ReadAllBytes(KeyFile).SequenceEqual(verifier)) {
                File.WriteAllBytes(KeyFile + ".new", verifier);
                File.Move(KeyFile + ".new", KeyFile, true);
            }
            // Inherit exactly one explicit IPv4 peer from the existing managed
            // rule. Never widen a missing or ambiguous allow list.
            const string script = """
                $ErrorActionPreference='Stop'
                if (Get-NetFirewallRule -Name LocalFirstAiGatewayNative -ErrorAction SilentlyContinue) { exit 0 }
                $rule=Get-NetFirewallRule -Name LocalFirstAiGatewayOllama
                $filter=Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $rule
                $peer=$null
                if (@($filter.RemoteAddress).Count -ne 1 -or
                    ![Net.IPAddress]::TryParse(@($filter.RemoteAddress)[0],[ref]$peer) -or
                    $peer.AddressFamily -ne 'InterNetwork' -or $peer.Equals([Net.IPAddress]::Any)) { exit 1 }
                New-NetFirewallRule -Name LocalFirstAiGatewayNative -DisplayName 'Local First AI Gateway - native llama.cpp' -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $env:LFAG_BIND -LocalPort 11437 -RemoteAddress $peer.IPAddressToString -Program $env:LFAG_PROGRAM -Profile Any | Out-Null
                """;
            var start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,"WindowsPowerShell","v1.0","powershell.exe")) {
                UseShellExecute=false, CreateNoWindow=true,
                ArgumentList={"-NoProfile","-NonInteractive","-Command",script}
            };
            start.Environment["LFAG_BIND"] = cfg.ListenAddress;
            start.Environment["LFAG_PROGRAM"] = Environment.ProcessPath!;
            using var proc = Process.Start(start)!;
            if (!proc.WaitForExit(30000)) proc.Kill();
            if (!proc.HasExited || proc.ExitCode != 0) log("Native firewall rule unavailable. Check the managed Ollama rule.");
        } catch (Exception ex) { log("Native provisioning failed: " + ex.GetType().Name); }
    }
}
