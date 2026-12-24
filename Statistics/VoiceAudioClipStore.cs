using LocalFirstAiGateway.Audio;
using Microsoft.Data.Sqlite;

namespace LocalFirstAiGateway.Statistics;

public sealed record RetainedAudioClip(byte[] Bytes, string ContentType);

/// <summary>
/// Bounded, opt-in SQLite store for retained voice turn audio clips (only populated when AudioClipRetentionEnabled is true).
/// Stores up to two lossless 16 kHz 16-bit mono FLAC clips per voice run (transparently serving legacy PCM16 clips as WAV):
///   - unprocessed: audio that passed Stages 1-3 (endpointed/trimmed, unmutated PCM)
///   - processed: audio mutated by Stage 4 GPU Target Speaker Extraction (only stored when Stage 4 ran)
/// Uses PRAGMA journal_mode=DELETE and PRAGMA secure_delete=ON so deleted/pruned audio is zeroed on disk.
/// </summary>
public sealed class VoiceAudioClipStore
{
    public const int DefaultRetentionDays = 14;
    public const int DefaultMaxClips = 100;
    public const int DefaultMaxClipSeconds = 32;
    public const int MinMaxClips = 10;
    public const int MaxAllowedClips = 5000;
    public const int MinClipSeconds = 5;
    public const int MaxAllowedClipSeconds = 120;

    private readonly object gate = new();
    private readonly string path;
    private readonly ILogger log;
    private readonly TimeProvider clock;
    private bool initialized;

    public VoiceAudioClipStore(string path, ILogger log, TimeProvider? clock = null)
    {
        this.path = path;
        this.log = log;
        this.clock = clock ?? TimeProvider.System;
    }

    private SqliteConnection Open()
    {
        var dir = Path.GetDirectoryName(Path.GetFullPath(path));
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        var connection = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = path, Pooling = false, DefaultTimeout = 2 }.ToString());
        try
        {
            connection.Open();
            if (!initialized)
            {
                using var cmd = connection.CreateCommand();
                cmd.CommandText = "PRAGMA journal_mode=DELETE; CREATE TABLE IF NOT EXISTS voice_audio_clips (run_key TEXT PRIMARY KEY, updated_at INTEGER NOT NULL, unprocessed_pcm BLOB, processed_pcm BLOB); CREATE INDEX IF NOT EXISTS ix_voice_audio_updated ON voice_audio_clips(updated_at DESC, run_key DESC);";
                cmd.ExecuteNonQuery();
                if (!OperatingSystem.IsWindows()) File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite);
                initialized = true;
            }
            using var pragma = connection.CreateCommand();
            pragma.CommandText = "PRAGMA secure_delete=ON";
            pragma.ExecuteNonQuery();
            return connection;
        }
        catch { connection.Dispose(); throw; }
    }

    private static void Param(SqliteCommand cmd, string key, object? value) =>
        cmd.Parameters.AddWithValue(key, value ?? DBNull.Value);

    private static bool StorageError(Exception e) =>
        e is SqliteException or IOException or UnauthorizedAccessException or InvalidOperationException or TypeInitializationException or DllNotFoundException;

    private static byte[]? EncodeBoundedFlac(byte[]? pcm, int maxClipSeconds)
    {
        if (pcm is null || pcm.Length < 2) return null;
        int maxBytes = Math.Clamp(maxClipSeconds, MinClipSeconds, MaxAllowedClipSeconds) * AudioConstants.BytesPerSecond;
        int len = Math.Min(pcm.Length, maxBytes);
        len -= len % 2;
        if (len < 2) return null;
        return FlacCodec.EncodePcm16Mono(pcm.AsSpan(0, len), AudioConstants.SampleRate);
    }

    private void Prune(SqliteConnection connection, int days, int maxClips)
    {
        int clampedDays = Math.Clamp(days, 1, 365);
        int clampedMax = Math.Clamp(maxClips, 1, MaxAllowedClips);
        using var cmd = connection.CreateCommand();
        cmd.CommandText = "DELETE FROM voice_audio_clips WHERE updated_at < $cutoff; DELETE FROM voice_audio_clips WHERE run_key IN (SELECT run_key FROM voice_audio_clips ORDER BY updated_at DESC, run_key DESC LIMIT -1 OFFSET $max);";
        Param(cmd, "$cutoff", clock.GetUtcNow().AddDays(-clampedDays).ToUnixTimeMilliseconds());
        Param(cmd, "$max", clampedMax);
        cmd.ExecuteNonQuery();
    }

    public bool Save(string runKey, byte[]? unprocessedPcm, byte[]? processedPcm, int days, int maxClips, int maxClipSeconds = DefaultMaxClipSeconds, Func<bool>? allowed = null)
    {
        if (string.IsNullOrWhiteSpace(runKey)) return false;
        byte[]? rawFlac = EncodeBoundedFlac(unprocessedPcm, maxClipSeconds);
        byte[]? procFlac = EncodeBoundedFlac(processedPcm, maxClipSeconds);
        if (rawFlac is null && procFlac is null) return false;

        lock (gate) try
        {
            if (allowed?.Invoke() == false) return false;
            using var connection = Open();
            using var cmd = connection.CreateCommand();
            cmd.CommandText = "INSERT INTO voice_audio_clips(run_key, updated_at, unprocessed_pcm, processed_pcm) VALUES ($key, $updated, $raw, $proc) " +
                "ON CONFLICT(run_key) DO UPDATE SET updated_at=$updated, unprocessed_pcm=$raw, processed_pcm=$proc";
            Param(cmd, "$key", runKey);
            Param(cmd, "$updated", clock.GetUtcNow().ToUnixTimeMilliseconds());
            Param(cmd, "$raw", rawFlac);
            Param(cmd, "$proc", procFlac);
            cmd.ExecuteNonQuery();
            Prune(connection, days, maxClips);
            return true;
        }
        catch (Exception e) when (StorageError(e))
        {
            log.LogWarning("Voice audio clip write failed ({Type})", e.GetType().Name);
            return false;
        }
    }

    public Dictionary<string, (bool HasUnprocessed, bool HasProcessed)> HasClips(IEnumerable<string> runKeys, int days, int maxClips)
    {
        var result = new Dictionary<string, (bool, bool)>(StringComparer.Ordinal);
        var distinct = runKeys.Where(k => !string.IsNullOrWhiteSpace(k)).Distinct(StringComparer.Ordinal).ToArray();
        if (distinct.Length == 0) return result;

        lock (gate) try
        {
            if (!File.Exists(path)) return result;
            using var connection = Open();
            Prune(connection, days, maxClips);
            using var cmd = connection.CreateCommand();
            cmd.CommandText = "SELECT CASE WHEN length(unprocessed_pcm) > 0 THEN 1 ELSE 0 END, CASE WHEN length(processed_pcm) > 0 THEN 1 ELSE 0 END FROM voice_audio_clips WHERE run_key=$key";
            var keyParam = cmd.Parameters.Add("$key", SqliteType.Text);
            foreach (var key in distinct)
            {
                keyParam.Value = key;
                using var reader = cmd.ExecuteReader();
                if (reader.Read())
                    result[key] = (reader.GetInt32(0) != 0, reader.GetInt32(1) != 0);
            }
        }
        catch (Exception e) when (StorageError(e))
        {
            log.LogWarning("Voice audio clip lookup failed ({Type})", e.GetType().Name);
        }
        return result;
    }

    public RetainedAudioClip? TryGetAudioClip(string runKey, string variant, int days, int maxClips)
    {
        if (string.IsNullOrWhiteSpace(runKey)) return null;
        string? column = variant switch
        {
            "unprocessed" => "unprocessed_pcm",
            "processed" => "processed_pcm",
            _ => null
        };
        if (column is null) return null;

        lock (gate) try
        {
            if (!File.Exists(path)) return null;
            using var connection = Open();
            Prune(connection, days, maxClips);
            using var cmd = connection.CreateCommand();
            cmd.CommandText = $"SELECT {column} FROM voice_audio_clips WHERE run_key=$key";
            Param(cmd, "$key", runKey);
            if (cmd.ExecuteScalar() is not byte[] blob || blob.Length < 2) return null;
            if (FlacCodec.IsFlac(blob))
                return new RetainedAudioClip(blob, "audio/flac");
            return new RetainedAudioClip(AudioDsp.WrapPcm16AsWav(blob), "audio/wav");
        }
        catch (Exception e) when (StorageError(e))
        {
            log.LogWarning("Voice audio clip read failed ({Type})", e.GetType().Name);
            return null;
        }
    }

    public int Delete(string? runKey)
    {
        lock (gate) try
        {
            if (!File.Exists(path)) return 0;
            using var connection = Open();
            using var cmd = connection.CreateCommand();
            cmd.CommandText = runKey is null ? "DELETE FROM voice_audio_clips" : "DELETE FROM voice_audio_clips WHERE run_key=$key";
            if (runKey is not null) Param(cmd, "$key", runKey);
            return cmd.ExecuteNonQuery();
        }
        catch (Exception e) when (StorageError(e)) { return 0; }
    }

    public void Sweep(int days, int maxClips)
    {
        lock (gate) try
        {
            if (!File.Exists(path)) return;
            using var connection = Open();
            Prune(connection, days, maxClips);
        }
        catch (Exception e) when (StorageError(e))
        {
            log.LogWarning("Voice audio clip retention failed ({Type})", e.GetType().Name);
        }
    }
}
