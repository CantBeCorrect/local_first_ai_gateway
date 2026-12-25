using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;

// Keep the native credential on the individual request. This client also
// probes the unauthenticated Ollama port after a switch.
internal sealed class BackendProbe(string address, string token, bool standalone)
{
    readonly string key = Convert.ToBase64String(SHA256.HashData(Encoding.UTF8.GetBytes("lfag-native-v1|" + token)));
    bool selected;
    public bool Native => standalone || selected;
    public void Select(bool enabled) => selected = enabled;

    public HttpRequestMessage Request()
    {
        var request = new HttpRequestMessage(HttpMethod.Get, $"http://{address}:{(Native ? 11437 : 11434)}/api/version");
        if (Native) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", key);
        return request;
    }
}
