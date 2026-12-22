using System.Buffers.Binary;
using System.Security.Cryptography;

namespace LocalFirstAiGateway.Audio;

/// <summary>
/// Pure-C#, zero-dependency RFC 9639 Subset lossless FLAC encoder and decoder for 16-bit mono PCM.
/// Uses CONSTANT, FIXED (orders 0-4 with exact bit-optimal Rice partition coding), and VERBATIM subframes,
/// complete with STREAMINFO MD5 verification, frame header CRC-8, and frame footer CRC-16.
/// </summary>
public static class FlacCodec
{
    private const int DefaultBlockSize = 4096;

    private static readonly byte[] Crc8Table = BuildCrc8Table();
    private static readonly ushort[] Crc16Table = BuildCrc16Table();

    public static bool IsFlac(ReadOnlySpan<byte> data) =>
        data.Length >= 42 &&
        data[0] == (byte)'f' &&
        data[1] == (byte)'L' &&
        data[2] == (byte)'a' &&
        data[3] == (byte)'C';

    public static byte[] EncodePcm16Mono(ReadOnlySpan<byte> pcm16, int sampleRate = AudioConstants.SampleRate)
    {
        if (sampleRate is < 1 or > 655_350)
            throw new ArgumentOutOfRangeException(nameof(sampleRate));

        int alignedBytes = pcm16.Length - (pcm16.Length % 2);
        int totalSamples = alignedBytes / 2;
        if (totalSamples == 0)
            throw new ArgumentException("PCM16 input must contain at least one sample.", nameof(pcm16));

        var samples = new short[totalSamples];
        for (int i = 0; i < totalSamples; i++)
            samples[i] = BinaryPrimitives.ReadInt16LittleEndian(pcm16.Slice(i * 2, 2));

        int blockSize = Math.Min(DefaultBlockSize, totalSamples);
        int streamInfoBlockSize = Math.Max(16, blockSize);
        byte[] md5 = MD5.HashData(pcm16.Slice(0, alignedBytes));

        using var output = new MemoryStream(Math.Max(128, alignedBytes / 2));

        // 1. Stream marker: "fLaC"
        output.Write("fLaC"u8);

        // 2. METADATA_BLOCK_STREAMINFO (is_last=1, type=0, length=34)
        Span<byte> streamInfo = stackalloc byte[38];
        streamInfo[0] = 0x80; // last metadata block, STREAMINFO (0)
        streamInfo[1] = 0x00;
        streamInfo[2] = 0x00;
        streamInfo[3] = 34;
        BinaryPrimitives.WriteUInt16BigEndian(streamInfo.Slice(4, 2), (ushort)streamInfoBlockSize);  // min block size
        BinaryPrimitives.WriteUInt16BigEndian(streamInfo.Slice(6, 2), (ushort)streamInfoBlockSize);  // max block size
        // min/max frame size = 0 (unknown) -> bytes 8..13 remain 0
        // Packed 64 bits: sampleRate (20) | channels-1 (3) | bps-1 (5) | totalSamples (36)
        ulong packed = ((ulong)(uint)sampleRate << 44) | (0UL << 41) | (15UL << 36) | ((ulong)(uint)totalSamples & 0xF_FFFF_FFFFUL);
        BinaryPrimitives.WriteUInt64BigEndian(streamInfo.Slice(14, 8), packed);
        md5.CopyTo(streamInfo.Slice(22, 16));
        output.Write(streamInfo);

        // 3. Encode fixed-blocksize frames
        var frameWriter = new BitWriter();
        int frameIndex = 0;
        for (int offset = 0; offset < totalSamples; offset += blockSize, frameIndex++)
        {
            int n = Math.Min(blockSize, totalSamples - offset);
            ReadOnlySpan<short> block = samples.AsSpan(offset, n);
            frameWriter.Reset();
            EncodeFrame(frameWriter, block, frameIndex, sampleRate);
            output.Write(frameWriter.WrittenSpan);
        }

        return output.ToArray();
    }

    public static byte[] DecodePcm16Mono(ReadOnlySpan<byte> flac)
    {
        if (!IsFlac(flac))
            throw new InvalidDataException("Missing fLaC stream marker.");

        int pos = 4;
        int channels = 0;
        int bitsPerSample = 0;
        long totalSamples = 0;
        byte[]? expectedMd5 = null;
        bool lastMeta = false;

        while (!lastMeta)
        {
            if (pos + 4 > flac.Length) throw new InvalidDataException("Truncated metadata block header.");
            byte hdr = flac[pos];
            lastMeta = (hdr & 0x80) != 0;
            int blockType = hdr & 0x7F;
            int blockLen = (flac[pos + 1] << 16) | (flac[pos + 2] << 8) | flac[pos + 3];
            pos += 4;
            if (pos + blockLen > flac.Length) throw new InvalidDataException("Truncated metadata block body.");

            if (blockType == 0)
            {
                if (blockLen < 34) throw new InvalidDataException("Invalid STREAMINFO length.");
                ulong packed = BinaryPrimitives.ReadUInt64BigEndian(flac.Slice(pos + 10, 8));
                channels = (int)((packed >> 41) & 0x7) + 1;
                bitsPerSample = (int)((packed >> 36) & 0x1F) + 1;
                totalSamples = (long)(packed & 0xF_FFFF_FFFFUL);
                expectedMd5 = flac.Slice(pos + 18, 16).ToArray();
                if (channels != 1 || bitsPerSample != 16)
                    throw new InvalidDataException($"Only 16-bit mono FLAC is supported (got {bitsPerSample}-bit, {channels} ch).");
            }
            pos += blockLen;
        }

        if (expectedMd5 is null)
            throw new InvalidDataException("Missing STREAMINFO block.");

        var pcm = new MemoryStream(totalSamples > 0 && totalSamples <= 64_000_000 ? (int)totalSamples * 2 : 4096);
        var reader = new BitReader(flac, pos);
        Span<byte> tmp = stackalloc byte[2];

        while (reader.BytePosition < flac.Length)
        {
            int frameStart = reader.BytePosition;
            uint syncAndFlags = reader.ReadBits(16);
            if ((syncAndFlags & 0xFFFCu) != 0xFFF8u)
                throw new InvalidDataException($"Invalid FLAC frame sync: 0x{syncAndFlags:X4}");
            bool variableBlock = (syncAndFlags & 1u) != 0;

            int bsCode = (int)reader.ReadBits(4);
            int srCode = (int)reader.ReadBits(4);
            int chCode = (int)reader.ReadBits(4);
            int ssCode = (int)reader.ReadBits(3);
            uint reserved = reader.ReadBits(1);
            if (chCode != 0 || reserved != 0)
                throw new InvalidDataException("Unsupported channel assignment or reserved frame bit.");
            if (ssCode is not (0 or 4))
                throw new InvalidDataException($"Unsupported sample size code: {ssCode}");

            // UTF-8 coded frame or sample number
            _ = reader.ReadUtf8Number(variableBlock);

            int blockSize = bsCode switch
            {
                1 => 192,
                >= 2 and <= 5 => 576 << (bsCode - 2),
                6 => (int)reader.ReadBits(8) + 1,
                7 => (int)reader.ReadBits(16) + 1,
                >= 8 and <= 15 => 256 << (bsCode - 8),
                _ => throw new InvalidDataException($"Invalid block size code: {bsCode}")
            };

            if (srCode == 12) _ = reader.ReadBits(8);
            else if (srCode is 13 or 14) _ = reader.ReadBits(16);
            else if (srCode == 15) throw new InvalidDataException("Invalid sample rate code 15.");

            int headerEnd = reader.BytePosition;
            byte headerCrc = (byte)reader.ReadBits(8);
            byte calcCrc8 = ComputeCrc8(flac.Slice(frameStart, headerEnd - frameStart));
            if (headerCrc != calcCrc8)
                throw new InvalidDataException($"FLAC frame header CRC-8 mismatch: expected 0x{headerCrc:X2}, got 0x{calcCrc8:X2}.");

            // Decode single mono subframe
            var blockSamples = DecodeSubframe(ref reader, blockSize, 16);
            reader.AlignToByte();

            int footerPos = reader.BytePosition;
            ushort frameCrc = (ushort)reader.ReadBits(16);
            ushort calcCrc16 = ComputeCrc16(flac.Slice(frameStart, footerPos - frameStart));
            if (frameCrc != calcCrc16)
                throw new InvalidDataException($"FLAC frame footer CRC-16 mismatch: expected 0x{frameCrc:X4}, got 0x{calcCrc16:X4}.");

            for (int i = 0; i < blockSamples.Length; i++)
            {
                BinaryPrimitives.WriteInt16LittleEndian(tmp, (short)blockSamples[i]);
                pcm.Write(tmp);
            }
        }

        byte[] result = pcm.ToArray();
        if (totalSamples > 0 && result.Length != totalSamples * 2)
            throw new InvalidDataException($"Decoded sample count mismatch: expected {totalSamples}, got {result.Length / 2}.");

        bool hasNonZeroMd5 = false;
        foreach (byte b in expectedMd5) { if (b != 0) { hasNonZeroMd5 = true; break; } }
        if (hasNonZeroMd5)
        {
            byte[] actualMd5 = MD5.HashData(result);
            if (!actualMd5.AsSpan().SequenceEqual(expectedMd5))
                throw new InvalidDataException("Decoded FLAC PCM MD5 mismatch.");
        }

        return result;
    }

    private static void EncodeFrame(BitWriter w, ReadOnlySpan<short> block, int frameIndex, int sampleRate)
    {
        int n = block.Length;
        int frameStart = w.ByteCount;

        // Sync (14 bits: 0x3FFE) + reserved (0) + fixed blocking strategy (0) -> 0xFFF8
        w.WriteByte(0xFF);
        w.WriteByte(0xF8);

        int bsCode = n switch
        {
            192 => 1,
            576 => 2,
            1152 => 3,
            2304 => 4,
            4608 => 5,
            256 => 8,
            512 => 9,
            1024 => 10,
            2048 => 11,
            4096 => 12,
            8192 => 13,
            16384 => 14,
            32768 => 15,
            <= 256 => 6,
            _ => 7
        };

        int srCode;
        if (sampleRate % 1000 == 0 && sampleRate / 1000 is >= 1 and <= 255)
            srCode = 12; // 8-bit kHz
        else if (sampleRate <= 65535)
            srCode = 13; // 16-bit Hz
        else
            srCode = 0;  // from STREAMINFO

        w.WriteByte((byte)((bsCode << 4) | srCode));
        // Channel assignment = 0 (mono, 4 bits) | Sample size = 4 (16-bit, 3 bits) | reserved = 0 (1 bit)
        w.WriteByte(0x08);

        // UTF-8 coded frame number
        WriteUtf8Number(w, (uint)frameIndex);

        if (bsCode == 6) w.WriteByte((byte)(n - 1));
        else if (bsCode == 7)
        {
            w.WriteByte((byte)(((n - 1) >> 8) & 0xFF));
            w.WriteByte((byte)((n - 1) & 0xFF));
        }

        if (srCode == 12) w.WriteByte((byte)(sampleRate / 1000));
        else if (srCode == 13)
        {
            w.WriteByte((byte)((sampleRate >> 8) & 0xFF));
            w.WriteByte((byte)(sampleRate & 0xFF));
        }

        byte crc8 = ComputeCrc8(w.WrittenSpan.Slice(frameStart));
        w.WriteByte(crc8);

        // Subframe encoding
        EncodeSubframe(w, block);

        w.AlignToByte();
        ushort crc16 = ComputeCrc16(w.WrittenSpan.Slice(frameStart));
        w.WriteByte((byte)(crc16 >> 8));
        w.WriteByte((byte)(crc16 & 0xFF));
    }

    private static void EncodeSubframe(BitWriter w, ReadOnlySpan<short> block)
    {
        int n = block.Length;

        // 1. CONSTANT subframe check (optimal for silence or flat runs)
        short first = block[0];
        bool isConstant = true;
        for (int i = 1; i < n; i++)
        {
            if (block[i] != first) { isConstant = false; break; }
        }
        if (isConstant)
        {
            w.WriteByte(0x00); // type=0 (CONSTANT), no wasted bits
            w.WriteBits((uint)(ushort)first, 16);
            return;
        }

        // 2. Evaluate FIXED linear predictors (orders 0..4) and pick best
        int maxOrder = Math.Min(4, n - 1);
        int bestOrder = -1;
        int bestPartitionOrder = 0;
        bool bestUseFiveBit = false;
        int[]? bestRiceParams = null;
        long[]? bestResiduals = null;
        long bestBits = (long)n * 16; // VERBATIM cost ceiling (excluding 8-bit subframe header)

        var residuals = new long[n];
        for (int order = 0; order <= maxOrder; order++)
        {
            ComputeFixedResiduals(block, order, residuals);

            int pOrder = ChoosePartitionOrder(n, order);
            int numPartitions = 1 << pOrder;
            int partSize = n >> pOrder;

            // Try 4-bit Rice (method 00) and 5-bit Rice (method 01) if needed
            for (int mode = 0; mode < 2; mode++)
            {
                bool fiveBit = mode == 1;
                int maxK = fiveBit ? 24 : 14;
                int paramBits = fiveBit ? 5 : 4;
                var riceParams = new int[numPartitions];
                long totalBits = order * 16L + 2 + 4; // warm-up + method + partition order
                bool possible = true;

                for (int p = 0; p < numPartitions; p++)
                {
                    int start = p == 0 ? order : p * partSize;
                    int end = (p + 1) * partSize;
                    if (!TryFindBestRiceParam(residuals, start, end, maxK, out int bestK, out long partBits))
                    {
                        possible = false;
                        break;
                    }
                    riceParams[p] = bestK;
                    totalBits += paramBits + partBits;
                    if (totalBits >= bestBits) { possible = false; break; }
                }

                if (possible && totalBits < bestBits)
                {
                    bestBits = totalBits;
                    bestOrder = order;
                    bestPartitionOrder = pOrder;
                    bestUseFiveBit = fiveBit;
                    bestRiceParams = riceParams;
                    bestResiduals = (long[])residuals.Clone();
                }

                // If 4-bit already succeeded well, 5-bit only adds 1 bit per partition unless 4-bit failed
                if (possible && !fiveBit) break;
            }
        }

        // 3. Emit FIXED if smaller than VERBATIM, else fall back to VERBATIM
        if (bestOrder >= 0 && bestRiceParams is not null && bestResiduals is not null)
        {
            w.WriteByte((byte)((8 + bestOrder) << 1)); // FIXED(order), no wasted bits
            for (int i = 0; i < bestOrder; i++)
                w.WriteBits((uint)(ushort)block[i], 16);

            w.WriteBits(bestUseFiveBit ? 1u : 0u, 2);
            w.WriteBits((uint)bestPartitionOrder, 4);

            int numPartitions = 1 << bestPartitionOrder;
            int partSize = n >> bestPartitionOrder;
            int paramBits = bestUseFiveBit ? 5 : 4;

            for (int p = 0; p < numPartitions; p++)
            {
                int k = bestRiceParams[p];
                w.WriteBits((uint)k, paramBits);
                int start = p == 0 ? bestOrder : p * partSize;
                int end = (p + 1) * partSize;
                uint mask = k == 0 ? 0u : (1u << k) - 1u;
                for (int i = start; i < end; i++)
                {
                    long r = bestResiduals[i];
                    ulong u = r >= 0 ? (ulong)(r << 1) : (ulong)(((-r) << 1) - 1);
                    ulong q = u >> k;
                    w.WriteUnary((int)q);
                    if (k > 0) w.WriteBits((uint)(u & mask), k);
                }
            }
            return;
        }

        // VERBATIM fallback: guaranteed never larger than raw PCM + frame framing
        w.WriteByte(0x02); // type=1 (VERBATIM), no wasted bits
        for (int i = 0; i < n; i++)
            w.WriteBits((uint)(ushort)block[i], 16);
    }

    private static void ComputeFixedResiduals(ReadOnlySpan<short> s, int order, long[] residuals)
    {
        int n = s.Length;
        switch (order)
        {
            case 0:
                for (int i = 0; i < n; i++) residuals[i] = s[i];
                break;
            case 1:
                for (int i = 1; i < n; i++) residuals[i] = (long)s[i] - s[i - 1];
                break;
            case 2:
                for (int i = 2; i < n; i++) residuals[i] = (long)s[i] - (2L * s[i - 1] - s[i - 2]);
                break;
            case 3:
                for (int i = 3; i < n; i++) residuals[i] = (long)s[i] - (3L * s[i - 1] - 3L * s[i - 2] + s[i - 3]);
                break;
            case 4:
                for (int i = 4; i < n; i++) residuals[i] = (long)s[i] - (4L * s[i - 1] - 6L * s[i - 2] + 4L * s[i - 3] - s[i - 4]);
                break;
        }
    }

    private static int ChoosePartitionOrder(int blockSize, int predictorOrder)
    {
        for (int p = 4; p >= 1; p--)
        {
            int parts = 1 << p;
            if ((blockSize % parts) == 0 && (blockSize / parts) > predictorOrder)
                return p;
        }
        return 0;
    }

    private static bool TryFindBestRiceParam(long[] residuals, int start, int end, int maxK, out int bestK, out long bestBits)
    {
        bestK = 0;
        bestBits = long.MaxValue;
        ulong maxU = 0;
        for (int i = start; i < end; i++)
        {
            long r = residuals[i];
            ulong u = r >= 0 ? (ulong)(r << 1) : (ulong)(((-r) << 1) - 1);
            if (u > maxU) maxU = u;
        }

        // Find smallest k where max quotient won't blow up unary coding
        int minSafeK = 0;
        while (minSafeK <= maxK && (maxU >> minSafeK) > 512) minSafeK++;
        if (minSafeK > maxK) return false;

        int count = end - start;
        for (int k = minSafeK; k <= maxK; k++)
        {
            long bits = (long)count * (k + 1);
            for (int i = start; i < end; i++)
            {
                long r = residuals[i];
                ulong u = r >= 0 ? (ulong)(r << 1) : (ulong)(((-r) << 1) - 1);
                bits += (long)(u >> k);
                if (bits >= bestBits) break;
            }
            if (bits < bestBits)
            {
                bestBits = bits;
                bestK = k;
            }
        }
        return bestBits < long.MaxValue;
    }

    private static int[] DecodeSubframe(ref BitReader r, int blockSize, int bps)
    {
        uint zeroPad = r.ReadBits(1);
        if (zeroPad != 0) throw new InvalidDataException("Non-zero subframe padding bit.");
        int type = (int)r.ReadBits(6);
        int wasted = 0;
        if (r.ReadBits(1) != 0)
        {
            wasted = 1;
            while (r.ReadBits(1) == 0) wasted++;
        }
        int effectiveBps = bps - wasted;
        var samples = new int[blockSize];

        if (type == 0) // CONSTANT
        {
            int val = r.ReadSignedBits(effectiveBps);
            Array.Fill(samples, val);
        }
        else if (type == 1) // VERBATIM
        {
            for (int i = 0; i < blockSize; i++)
                samples[i] = r.ReadSignedBits(effectiveBps);
        }
        else if (type is >= 8 and <= 12) // FIXED
        {
            int order = type - 8;
            for (int i = 0; i < order; i++)
                samples[i] = r.ReadSignedBits(effectiveBps);
            DecodeResidual(ref r, samples, blockSize, order);
            RestoreFixed(samples, order);
        }
        else
        {
            throw new InvalidDataException($"Unsupported FLAC subframe type: {type}");
        }

        if (wasted > 0)
        {
            for (int i = 0; i < blockSize; i++) samples[i] <<= wasted;
        }
        return samples;
    }

    private static void DecodeResidual(ref BitReader r, int[] samples, int blockSize, int order)
    {
        int method = (int)r.ReadBits(2);
        if (method is not (0 or 1))
            throw new InvalidDataException($"Unsupported residual coding method: {method}");
        int paramBits = method == 0 ? 4 : 5;
        int escapeCode = method == 0 ? 15 : 31;

        int pOrder = (int)r.ReadBits(4);
        int numPartitions = 1 << pOrder;
        int partSize = blockSize >> pOrder;
        int idx = order;

        for (int p = 0; p < numPartitions; p++)
        {
            int count = p == 0 ? partSize - order : partSize;
            int riceParam = (int)r.ReadBits(paramBits);
            if (riceParam == escapeCode)
            {
                int rawBits = (int)r.ReadBits(5);
                for (int i = 0; i < count; i++)
                    samples[idx++] = rawBits == 0 ? 0 : r.ReadSignedBits(rawBits);
            }
            else
            {
                for (int i = 0; i < count; i++)
                {
                    uint q = 0;
                    while (r.ReadBits(1) == 0) q++;
                    uint rem = riceParam > 0 ? r.ReadBits(riceParam) : 0u;
                    ulong u = ((ulong)q << riceParam) | rem;
                    long signedVal = (u & 1UL) == 0 ? (long)(u >> 1) : -(long)((u >> 1) + 1);
                    samples[idx++] = (int)signedVal;
                }
            }
        }
    }

    private static void RestoreFixed(int[] s, int order)
    {
        int n = s.Length;
        switch (order)
        {
            case 1:
                for (int i = 1; i < n; i++) s[i] += s[i - 1];
                break;
            case 2:
                for (int i = 2; i < n; i++) s[i] += 2 * s[i - 1] - s[i - 2];
                break;
            case 3:
                for (int i = 3; i < n; i++) s[i] += 3 * s[i - 1] - 3 * s[i - 2] + s[i - 3];
                break;
            case 4:
                for (int i = 4; i < n; i++) s[i] += 4 * s[i - 1] - 6 * s[i - 2] + 4 * s[i - 3] - s[i - 4];
                break;
        }
    }

    private static void WriteUtf8Number(BitWriter w, uint value)
    {
        if (value <= 0x7Fu)
        {
            w.WriteByte((byte)value);
        }
        else if (value <= 0x7FFu)
        {
            w.WriteByte((byte)(0xC0u | (value >> 6)));
            w.WriteByte((byte)(0x80u | (value & 0x3Fu)));
        }
        else if (value <= 0xFFFFu)
        {
            w.WriteByte((byte)(0xE0u | (value >> 12)));
            w.WriteByte((byte)(0x80u | ((value >> 6) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | (value & 0x3Fu)));
        }
        else if (value <= 0x1FFFFFu)
        {
            w.WriteByte((byte)(0xF0u | (value >> 18)));
            w.WriteByte((byte)(0x80u | ((value >> 12) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | ((value >> 6) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | (value & 0x3Fu)));
        }
        else if (value <= 0x3FFFFFFu)
        {
            w.WriteByte((byte)(0xF8u | (value >> 24)));
            w.WriteByte((byte)(0x80u | ((value >> 18) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | ((value >> 12) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | ((value >> 6) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | (value & 0x3Fu)));
        }
        else
        {
            w.WriteByte((byte)(0xFCu | (value >> 30)));
            w.WriteByte((byte)(0x80u | ((value >> 24) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | ((value >> 18) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | ((value >> 12) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | ((value >> 6) & 0x3Fu)));
            w.WriteByte((byte)(0x80u | (value & 0x3Fu)));
        }
    }

    private static byte[] BuildCrc8Table()
    {
        var table = new byte[256];
        for (int i = 0; i < 256; i++)
        {
            int crc = i;
            for (int b = 0; b < 8; b++)
                crc = (crc & 0x80) != 0 ? ((crc << 1) ^ 0x07) & 0xFF : (crc << 1) & 0xFF;
            table[i] = (byte)crc;
        }
        return table;
    }

    private static ushort[] BuildCrc16Table()
    {
        var table = new ushort[256];
        for (int i = 0; i < 256; i++)
        {
            int crc = i << 8;
            for (int b = 0; b < 8; b++)
                crc = (crc & 0x8000) != 0 ? ((crc << 1) ^ 0x8005) & 0xFFFF : (crc << 1) & 0xFFFF;
            table[i] = (ushort)crc;
        }
        return table;
    }

    internal static byte ComputeCrc8(ReadOnlySpan<byte> data)
    {
        byte crc = 0;
        for (int i = 0; i < data.Length; i++)
            crc = Crc8Table[crc ^ data[i]];
        return crc;
    }

    internal static ushort ComputeCrc16(ReadOnlySpan<byte> data)
    {
        ushort crc = 0;
        for (int i = 0; i < data.Length; i++)
            crc = (ushort)((crc << 8) ^ Crc16Table[((crc >> 8) ^ data[i]) & 0xFF]);
        return crc;
    }

    private sealed class BitWriter
    {
        private byte[] buf = new byte[16384];
        private int count;
        private ulong bitBuf;
        private int bitCount;

        public int ByteCount => count;
        public ReadOnlySpan<byte> WrittenSpan => buf.AsSpan(0, count);

        public void Reset()
        {
            count = 0;
            bitBuf = 0;
            bitCount = 0;
        }

        private void EnsureCapacity(int extra)
        {
            if (count + extra <= buf.Length) return;
            Array.Resize(ref buf, Math.Max(buf.Length * 2, count + extra + 4096));
        }

        public void WriteByte(byte b)
        {
            if (bitCount == 0)
            {
                EnsureCapacity(1);
                buf[count++] = b;
            }
            else
            {
                WriteBits(b, 8);
            }
        }

        public void WriteBits(uint value, int bits)
        {
            if (bits == 0) return;
            ulong mask = bits == 32 ? 0xFFFF_FFFFUL : (1UL << bits) - 1UL;
            bitBuf = (bitBuf << bits) | (value & mask);
            bitCount += bits;
            if (bitCount >= 8) FlushBytes();
        }

        public void WriteUnary(int zeros)
        {
            while (zeros >= 32)
            {
                WriteBits(0u, 32);
                zeros -= 32;
            }
            if (zeros > 0) WriteBits(0u, zeros);
            WriteBits(1u, 1);
        }

        public void AlignToByte()
        {
            if (bitCount > 0)
            {
                int pad = 8 - (bitCount % 8);
                if (pad < 8)
                {
                    bitBuf <<= pad;
                    bitCount += pad;
                }
                FlushBytes();
            }
        }

        private void FlushBytes()
        {
            int fullBytes = bitCount >> 3;
            EnsureCapacity(fullBytes);
            while (bitCount >= 8)
            {
                bitCount -= 8;
                buf[count++] = (byte)((bitBuf >> bitCount) & 0xFFUL);
            }
            bitBuf &= bitCount == 0 ? 0UL : (1UL << bitCount) - 1UL;
        }
    }

    private ref struct BitReader
    {
        private readonly ReadOnlySpan<byte> data;
        private int bytePos;
        private uint bitBuf;
        private int bitCount;

        public int BytePosition => bytePos;

        public BitReader(ReadOnlySpan<byte> data, int startByte)
        {
            this.data = data;
            bytePos = startByte;
            bitBuf = 0;
            bitCount = 0;
        }

        public uint ReadBits(int bits)
        {
            uint result = 0;
            int remaining = bits;
            while (remaining > 0)
            {
                if (bitCount == 0)
                {
                    if (bytePos >= data.Length)
                        throw new InvalidDataException("Unexpected end of FLAC bitstream.");
                    bitBuf = data[bytePos++];
                    bitCount = 8;
                }
                int take = Math.Min(remaining, bitCount);
                bitCount -= take;
                result = (result << take) | ((bitBuf >> bitCount) & ((1u << take) - 1u));
                remaining -= take;
            }
            return result;
        }

        public int ReadSignedBits(int bits)
        {
            uint raw = ReadBits(bits);
            uint signBit = 1u << (bits - 1);
            return (raw & signBit) != 0 ? (int)(raw | (~0u << bits)) : (int)raw;
        }

        public void AlignToByte()
        {
            bitBuf = 0;
            bitCount = 0;
        }

        public ulong ReadUtf8Number(bool allow7Byte)
        {
            uint first = ReadBits(8);
            if ((first & 0x80u) == 0) return first;
            int extra;
            ulong val;
            if ((first & 0xE0u) == 0xC0u) { extra = 1; val = first & 0x1Fu; }
            else if ((first & 0xF0u) == 0xE0u) { extra = 2; val = first & 0x0Fu; }
            else if ((first & 0xF8u) == 0xF0u) { extra = 3; val = first & 0x07u; }
            else if ((first & 0xFCu) == 0xF8u) { extra = 4; val = first & 0x03u; }
            else if ((first & 0xFEu) == 0xFCu) { extra = 5; val = first & 0x01u; }
            else if (allow7Byte && first == 0xFEu) { extra = 6; val = 0; }
            else throw new InvalidDataException($"Invalid FLAC UTF-8 leading byte: 0x{first:X2}");

            for (int i = 0; i < extra; i++)
            {
                uint cont = ReadBits(8);
                if ((cont & 0xC0u) != 0x80u)
                    throw new InvalidDataException($"Invalid FLAC UTF-8 continuation byte: 0x{cont:X2}");
                val = (val << 6) | (cont & 0x3Fu);
            }
            return val;
        }
    }
}
