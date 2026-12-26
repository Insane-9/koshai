"""Audio container probing — just enough to know how long a clip is before paying for it.

No decoding, no dependencies: each probe reads the container's own bookkeeping. ``None``
means "cannot tell" (streamed WebM / fragmented MP4 without a duration header, unknown
container); callers then fall back to a byte ceiling.
"""

from __future__ import annotations

import io
import struct
import wave

_MP3_BITRATES_V1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MP3_BITRATES_V2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _wav(data: bytes) -> float | None:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    pos, byte_rate = 12, 0
    while pos + 8 <= len(data):
        chunk, size = data[pos:pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        body = pos + 8
        if chunk == b"fmt " and body + 16 <= len(data):
            byte_rate = struct.unpack_from("<I", data, body + 8)[0]
        elif chunk == b"data":
            if byte_rate <= 0:
                return None
            available = len(data) - body
            # Streamed WAVs carry 0 or 0xFFFFFFFF as the data size: trust the bytes we actually have.
            actual = available if size in (0, 0xFFFFFFFF) or size > available else size
            return actual / byte_rate
        pos = body + size + (size & 1)
    return None


def _flac(data: bytes) -> float | None:
    if len(data) < 42 or data[:4] != b"fLaC" or (data[4] & 0x7F) != 0:
        return None
    info = data[8:42]
    packed = int.from_bytes(info[10:18], "big")
    sample_rate = packed >> 44
    total_samples = packed & ((1 << 36) - 1)
    if sample_rate == 0 or total_samples == 0:
        return None
    return total_samples / sample_rate


def _ogg(data: bytes) -> float | None:
    if data[:4] != b"OggS" or len(data) < 64:
        return None
    segments = data[26]
    payload = data[27 + segments: 27 + segments + 64]
    rate, pre_skip = 0, 0
    if payload[:8] == b"OpusHead" and len(payload) >= 12:
        rate, pre_skip = 48000, struct.unpack_from("<H", payload, 10)[0]
    elif payload[:7] == b"\x01vorbis" and len(payload) >= 16:
        rate = struct.unpack_from("<I", payload, 12)[0]
    if rate <= 0:
        return None
    last = data.rfind(b"OggS")
    if last < 0 or last + 14 > len(data):
        return None
    granule = struct.unpack_from("<q", data, last + 6)[0]
    if granule <= 0:
        return None
    return max(0, granule - pre_skip) / rate


def _mp4(data: bytes) -> float | None:
    def boxes(start: int, end: int):  # type: ignore[no-untyped-def]
        pos = start
        while pos + 8 <= end:
            size = struct.unpack_from(">I", data, pos)[0]
            kind = data[pos + 4:pos + 8]
            header = 8
            if size == 1 and pos + 16 <= end:
                size = struct.unpack_from(">Q", data, pos + 8)[0]
                header = 16
            elif size == 0:
                size = end - pos
            if size < header or pos + size > end:
                return
            yield kind, pos + header, pos + size
            pos += size

    for kind, start, end in boxes(0, len(data)):
        if kind != b"moov":
            continue
        for inner, istart, iend in boxes(start, end):
            if inner != b"mvhd" or iend - istart < 20:
                continue
            version = data[istart]
            if version == 1 and iend - istart >= 32:
                timescale = struct.unpack_from(">I", data, istart + 20)[0]
                duration = struct.unpack_from(">Q", data, istart + 24)[0]
            else:
                timescale = struct.unpack_from(">I", data, istart + 12)[0]
                duration = struct.unpack_from(">I", data, istart + 16)[0]
            if timescale and duration and duration not in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                return duration / timescale
    return None


def _mp3(data: bytes) -> float | None:
    pos = 0
    if data[:3] == b"ID3" and len(data) >= 10:
        size = (data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F)
        pos = 10 + size
    limit = min(len(data) - 4, pos + 8192)
    while pos < limit:
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
            version = (data[pos + 1] >> 3) & 0x3  # 3 = MPEG1, 2 = MPEG2, 0 = MPEG2.5
            layer = (data[pos + 1] >> 1) & 0x3  # 1 = Layer III
            bitrate_idx = data[pos + 2] >> 4
            rate_idx = (data[pos + 2] >> 2) & 0x3
            if version != 1 and layer == 1 and rate_idx != 3 and bitrate_idx not in (0, 15):
                sample_rate = _MP3_RATES[version][rate_idx]
                kbps = (_MP3_BITRATES_V1_L3 if version == 3 else _MP3_BITRATES_V2_L3)[bitrate_idx]
                samples_per_frame = 1152 if version == 3 else 576
                window = data[pos:pos + 200]
                for tag in (b"Xing", b"Info"):
                    at = window.find(tag)
                    if at >= 0 and len(window) >= at + 12 and struct.unpack_from(">I", window, at + 4)[0] & 0x1:
                        frames = struct.unpack_from(">I", window, at + 8)[0]
                        if frames:
                            return frames * samples_per_frame / sample_rate
                return (len(data) - pos) * 8 / (kbps * 1000)  # constant-bit-rate estimate
        pos += 1
    return None


def _vint(data: bytes, pos: int, *, keep_marker: bool) -> tuple[int, int, bool]:
    """An EBML variable-length integer: (value, next position, whether it means "unknown size")."""
    first = data[pos]
    width = 9 - first.bit_length()
    if width > 8 or pos + width > len(data):
        raise ValueError("bad EBML integer")
    value = int.from_bytes(data[pos:pos + width], "big")
    bare = value & ((1 << (7 * width)) - 1)
    return (value if keep_marker else bare), pos + width, bare == (1 << (7 * width)) - 1


def _live_webm(data: bytes, pos: int, scale_ns: int) -> float | None:
    """Browser recordings carry no duration, so use the time of the last audio block (plus one 20 ms packet)."""
    if pos < 0:
        return None
    base, last = 0, -1
    while pos < len(data) - 2:
        try:
            element, pos, _ = _vint(data, pos, keep_marker=True)
            size, pos, _unknown = _vint(data, pos, keep_marker=False)
        except (ValueError, IndexError):
            break
        if element in (0x1F43B675, 0xA0):  # Cluster, BlockGroup: look inside
            continue
        if element == 0xE7:  # Cluster timestamp
            base = int.from_bytes(data[pos:pos + size], "big")
        elif element in (0xA3, 0xA1) and pos + 3 <= len(data):  # SimpleBlock, Block: track, then a relative time
            last = max(last, base + struct.unpack_from(">h", data, pos + 1)[0])
        pos += size
    if last < 0:
        return None
    seconds = last * scale_ns / 1e9 + 0.02
    return seconds if seconds < 86_400 else None


def _webm(data: bytes) -> float | None:
    if data[:4] != b"\x1a\x45\xdf\xa3":
        return None
    cluster = data.find(b"\x1f\x43\xb6\x75")
    head = data[: cluster if cluster > 0 else 8192][:65536]
    scale_ns = 1_000_000
    at = head.find(b"\x2a\xd7\xb1")
    if at >= 0 and at + 4 < len(head) and 0x81 <= head[at + 3] <= 0x88:
        width = head[at + 3] & 0x0F
        scale_ns = int.from_bytes(head[at + 4:at + 4 + width], "big") or scale_ns
    at = head.find(b"\x44\x89")
    if at < 0 or at + 3 > len(head):
        return _live_webm(data, cluster, scale_ns)
    size = head[at + 2]
    try:
        if size == 0x84:
            ticks = struct.unpack_from(">f", head, at + 3)[0]
        elif size == 0x88:
            ticks = struct.unpack_from(">d", head, at + 3)[0]
        else:
            return None
    except struct.error:
        return None
    seconds = ticks * scale_ns / 1e9
    return seconds if 0 < seconds < 86_400 else None


_PROBES = {
    "audio/wav": _wav, "audio/x-wav": _wav, "audio/wave": _wav,
    "audio/flac": _flac, "audio/x-flac": _flac,
    "audio/ogg": _ogg, "audio/opus": _ogg,
    "audio/mp4": _mp4, "audio/x-m4a": _mp4, "audio/m4a": _mp4, "audio/aac": _mp4,
    "audio/mpeg": _mp3, "audio/mp3": _mp3,
    "audio/webm": _webm,
}


def probe_duration(data: bytes, mime: str | None = None) -> float | None:
    """Duration in seconds, or ``None`` when the container does not say."""
    probe = _PROBES.get((mime or "").split(";")[0].strip().lower())
    candidates = [probe] if probe else [_wav, _flac, _ogg, _webm, _mp4, _mp3]
    for fn in candidates:
        try:
            seconds = fn(data)
        except (struct.error, IndexError, ValueError, ZeroDivisionError):
            seconds = None
        if seconds is not None and seconds >= 0:
            return seconds
    return None


def pcm16_duration(byte_count: int, sample_rate: int = 16_000, channels: int = 1) -> float:
    return byte_count / (2 * channels * sample_rate)


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    """Wrap raw signed 16-bit little-endian PCM in a WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        out.writeframes(pcm[: len(pcm) - (len(pcm) % (2 * channels))])
    return buffer.getvalue()


def join_wavs(parts: list[bytes]) -> bytes:
    """Concatenate WAV files that share a format into one valid WAV."""
    if len(parts) == 1:
        return parts[0]
    buffer = io.BytesIO()
    params = None
    with wave.open(buffer, "wb") as out:
        for part in parts:
            with wave.open(io.BytesIO(part), "rb") as src:
                if params is None:
                    params = src.getparams()
                    out.setnchannels(params.nchannels)
                    out.setsampwidth(params.sampwidth)
                    out.setframerate(params.framerate)
                elif (src.getnchannels(), src.getsampwidth(), src.getframerate()) != (
                        params.nchannels, params.sampwidth, params.framerate):
                    raise ValueError("WAV parts do not share a format")
                out.writeframes(src.readframes(src.getnframes()))
    return buffer.getvalue()


def plain_wav(data: bytes) -> tuple[bytes, float]:
    """A mono 16-bit WAV and its length. Raises ``ValueError`` for anything else, except that 24-bit sound is made 16-bit."""
    try:
        with wave.open(io.BytesIO(data), "rb") as src:
            channels, width, rate, frames = src.getnchannels(), src.getsampwidth(), src.getframerate(), src.readframes(src.getnframes())
    except (wave.Error, EOFError, struct.error) as exc:
        raise ValueError("not a WAV") from exc
    if channels != 1 or width not in (2, 3) or not 8000 <= rate <= 48000:
        raise ValueError("not mono 16-bit sound")
    if width == 3:
        frames = frames[: len(frames) - len(frames) % 3]
        smaller = bytearray(len(frames) // 3 * 2)
        smaller[0::2], smaller[1::2] = frames[1::3], frames[2::3]
        frames = bytes(smaller)
    return pcm16_to_wav(frames, rate), len(frames) / (2 * rate)
