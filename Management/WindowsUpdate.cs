namespace LocalFirstAiGateway.Management;
public sealed record WindowsUpdateReport(string InstalledVersion,string? TargetVersion,string State);
public sealed record WindowsUpdateRequest(Guid Id,string TargetVersion);
