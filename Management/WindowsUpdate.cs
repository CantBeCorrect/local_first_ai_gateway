namespace LocalFirstAiGateway.Management;
public sealed record WindowsUpdateReport(string InstalledVersion,string? TargetVersion,string State,string? VerifiedVersion=null,string? CertificateFingerprint=null,DateTimeOffset? CertificateExpiry=null,string? RuntimeVersion=null,string? FailureStage=null);
public sealed record WindowsUpdateRequest(Guid Id,string TargetVersion);
