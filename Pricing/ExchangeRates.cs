using System.Globalization;
using System.Text.Json;
using System.Xml;
using System.Xml.Linq;
using LocalFirstAiGateway.Management;

namespace LocalFirstAiGateway.Pricing;

public sealed record ExchangeRate(decimal UsdToEur, DateOnly FixingDate, DateTimeOffset FetchedAt);
public sealed record CurrencyView(string DisplayCurrency, decimal? UsdToDisplay, decimal? UsdToEur, string Source, DateOnly? FixingDate, DateTimeOffset? FetchedAt, bool Stale);

// Public, fixed HTTPS endpoint. No user/provider data or credentials leave the gateway.
public sealed class ExchangeRates(string path,HttpClient http,ILogger log,TimeProvider? clock=null)
{
    private static readonly Uri Source=new("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml");
    private readonly TimeProvider time=clock??TimeProvider.System;
    private readonly SemaphoreSlim gate=new(1);
    private readonly object sync=new();
    private ExchangeRate? snapshot=Load(path);
    private static bool Valid(decimal rate)=>rate is >=0.01m and <=10m;
    private static ExchangeRate? Load(string path) {
        try {
            if(!File.Exists(path) || new FileInfo(path).Length>4096) return null;
            var value=JsonSerializer.Deserialize<ExchangeRate>(File.ReadAllText(path));
            return value is not null && Valid(value.UsdToEur)?value:null;
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or JsonException) { return null; }
    }
    public static ExchangeRate Parse(Stream data,DateTimeOffset now) {
        using var reader=XmlReader.Create(data,new XmlReaderSettings { DtdProcessing=DtdProcessing.Prohibit,XmlResolver=null,MaxCharactersInDocument=65536 });
        var xml=XDocument.Load(reader);
        var day=xml.Descendants().Single(e=>e.Name.LocalName=="Cube" && e.Attribute("time") is not null);
        var usd=day.Elements().Single(e=>e.Name.LocalName=="Cube" && (string?)e.Attribute("currency")=="USD");
        var fixing=DateOnly.ParseExact((string?)day.Attribute("time")??"","yyyy-MM-dd",CultureInfo.InvariantCulture);
        var perEuro=decimal.Parse((string?)usd.Attribute("rate")??"",NumberStyles.AllowDecimalPoint,CultureInfo.InvariantCulture);
        if(perEuro is <0.1m or >100m || fixing>DateOnly.FromDateTime(now.UtcDateTime) || fixing<DateOnly.FromDateTime(now.UtcDateTime.AddDays(-7))) throw new FormatException("Invalid or stale FX fixing.");
        var rate=1m/perEuro;
        if(!Valid(rate)) throw new FormatException("Invalid FX rate.");
        return new(rate,fixing,now);
    }
    public CurrencyView View(RuntimeSettings cfg) {
        if(cfg.UsdToEurRateMicros>0) {
            decimal rate=cfg.UsdToEurRateMicros/1000000m;
            return new(cfg.Currency,cfg.Currency=="USD"?1m:rate,rate,"manual",null,null,false);
        }
        lock(sync) {
            var now=time.GetUtcNow(); var day=DateOnly.FromDateTime(now.UtcDateTime);
            bool stale=snapshot is null || snapshot.FixingDate>day || snapshot.FixingDate<day.AddDays(-7) || snapshot.FetchedAt>now.AddMinutes(5) || now-snapshot.FetchedAt>TimeSpan.FromDays(7);
            decimal? rate=stale?null:snapshot!.UsdToEur;
            return new(cfg.Currency,cfg.Currency=="USD"?1m:rate,rate,snapshot is null?"unavailable":"ecb",snapshot?.FixingDate,snapshot?.FetchedAt,stale);
        }
    }
    public async Task RefreshAsync(bool force,CancellationToken ct) {
        if(!await gate.WaitAsync(0,ct)) return;
        try {
            lock(sync) if(!force && snapshot is not null && time.GetUtcNow()-snapshot.FetchedAt<TimeSpan.FromHours(24) && snapshot.FetchedAt<=time.GetUtcNow()) return;
            using var timeout=CancellationTokenSource.CreateLinkedTokenSource(ct); timeout.CancelAfter(TimeSpan.FromSeconds(6));
            using var res=await http.GetAsync(Source,HttpCompletionOption.ResponseHeadersRead,timeout.Token); res.EnsureSuccessStatusCode();
            await using var stream=await res.Content.ReadAsStreamAsync(timeout.Token);
            using var buffer=new MemoryStream(); var bytes=new byte[4096]; int n;
            while((n=await stream.ReadAsync(bytes.AsMemory(),timeout.Token))!=0) { if(buffer.Length+n>65536) throw new IOException("FX response too large."); buffer.Write(bytes,0,n); }
            buffer.Position=0; var next=Parse(buffer,time.GetUtcNow());
            string tmp=path+"."+Guid.NewGuid().ToString("N")+".tmp";
            try {
                var options=new FileStreamOptions { Mode=FileMode.CreateNew,Access=FileAccess.Write,Share=FileShare.None };
                if(!OperatingSystem.IsWindows()) options.UnixCreateMode=UnixFileMode.UserRead|UnixFileMode.UserWrite;
                using(var file=new FileStream(tmp,options)) { JsonSerializer.Serialize(file,next); file.Flush(true); }
                File.Move(tmp,path,true);
                lock(sync) snapshot=next;
            } finally { try { File.Delete(tmp); } catch(Exception e) when(e is IOException or UnauthorizedAccessException) { } }
        } catch(Exception e) when(e is HttpRequestException or IOException or UnauthorizedAccessException or XmlException or FormatException or InvalidOperationException or OverflowException or OperationCanceledException) { if(!ct.IsCancellationRequested) log.LogWarning("Exchange rate refresh failed ({Type}); retaining last valid rate",e.GetType().Name); }
        finally { gate.Release(); }
    }
    public async Task RunAsync(Func<RuntimeSettings> settings,CancellationToken ct) {
        try {
            while(!ct.IsCancellationRequested) {
                var cfg=settings();
                if(cfg.Currency=="EUR" && cfg.UsdToEurRateMicros==0) await RefreshAsync(false,ct);
                await Task.Delay(TimeSpan.FromHours(1),time,ct);
            }
        } catch(OperationCanceledException) when(ct.IsCancellationRequested) { }
    }
}

public static class CurrencyBudget
{
    // Settings currency changes are atomic, with a separate edit for monetary limits.
    // Never reinterpret old US cents as EUR cents or turn a tiny cap into unlimited.
    public static RuntimeSettings Migrate(RuntimeSettings before,RuntimeSettings after,decimal? usdToEur) {
        if(before.Currency==after.Currency) return after;
        static Dictionary<string,(int Daily,int Monthly)> Limits(RuntimeSettings s) {
            var result=new Dictionary<string,(int,int)> { [""]=(s.CloudDailyBudgetCents,s.CloudMonthlyBudgetCents) };
            foreach(var p in s.Providers) { result.Add(p.Id,(p.DailyBudgetCents,p.MonthlyBudgetCents)); foreach(var m in p.Models) result.Add(p.Id+"/"+m.Id,(m.DailyBudgetCents,m.MonthlyBudgetCents)); }
            return result;
        }
        var old=Limits(before); var next=Limits(after);
        if(old.Count!=next.Count || old.Any(p=>!next.TryGetValue(p.Key,out var value) || value!=p.Value)) throw new SettingsException("Change currency separately from budget limits and provider/model membership.");
        if(old.Values.All(v=>v.Daily==0 && v.Monthly==0)) return after;
        if(usdToEur is not decimal rate || rate is <0.01m or >10m) throw new SettingsException("A fresh exchange rate or manual override is required to convert existing budgets.");
        decimal multiplier=after.Currency=="EUR"?rate:1m/rate;
        int Convert(int cents) {
            if(cents==0) return 0;
            var value=Math.Max(1m,decimal.Floor(cents*multiplier));
            if(value>10000000) throw new SettingsException("Converted budget exceeds the supported maximum.");
            return (int)value;
        }
        return after with {CloudDailyBudgetCents=Convert(after.CloudDailyBudgetCents),CloudMonthlyBudgetCents=Convert(after.CloudMonthlyBudgetCents),
            Providers=after.Providers.Select(p=>p with {DailyBudgetCents=Convert(p.DailyBudgetCents),MonthlyBudgetCents=Convert(p.MonthlyBudgetCents),Models=p.Models.Select(m=>m with {DailyBudgetCents=Convert(m.DailyBudgetCents),MonthlyBudgetCents=Convert(m.MonthlyBudgetCents)}).ToArray()}).ToArray()};
    }
}
