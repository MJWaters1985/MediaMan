"""Frame timing: keep every video frame at the moment the original shows it, and prove it afterwards.

Encoders that write a raw video stream (chunked encodes, and the Dolby Vision / HDR10+ rewrites) lose the frames'
timestamps. Giving the frames evenly spaced times again is only right when the original had no gaps: many discs have
a few, and some have seconds of them, so even spacing moves the picture ahead of the sound after each gap. Instead,
the original's own frame times are read once, used to cut chunks at the right frames, and written back with the new
video. Before a new file replaces the original, every frame's time and the start and end of every audio track are
compared with the original's, relative to each other; any difference fails the job and keeps the original."""
from __future__ import annotations

FRAME_TOLERANCE = 0.0015    # seconds: Matroska stores milliseconds, so each side may round by up to half of one
AUDIO_TOLERANCE_COPY = 0.003      # mkvmerge re-derives some formats' packet times (AAC) from the sample count and
                                  # rounds them to the millisecond: up to ~2 ms of wobble with no drift
AUDIO_TOLERANCE_REENCODED = 0.040   # a re-encoded track may gain encoder padding: one E-AC-3 frame is 32 ms


def parse_packets(lines) -> tuple[list[float], list[int]]:
    """ffprobe `-show_entries packet=pts_time,size -of csv=p=0` output (video packets in file order) → the packets'
    presentation times in presentation order and their sizes in file order. Raises ValueError when a packet has
    no timestamp: those frames' times can't be kept, so the caller must not guess."""
    times, sizes = [], []
    for line in lines:
        f = line.strip().strip(",").split(",")
        if not f or f == [""]:
            continue
        if len(f) < 2 or f[0] in ("", "N/A"):
            raise ValueError("a video packet has no timestamp")
        times.append(round(float(f[0]), 6))
        sizes.append(int(f[1]))
    times.sort()
    return times, sizes


def kept_times(times: list[float], undecodable_at_start: int) -> list[float]:
    """The times of the frames a decoder actually outputs. A file cut on an open GOP starts with frames that need the
    missing previous GOP; they come before the first keyframe in presentation order, so they are the earliest
    times. (If that ever weren't so, the final comparison would fail the job.)"""
    return times[max(0, undecodable_at_start):]


def seek_time(kept: list[float], start_frame: int, file_start: float) -> float | None:
    """ffmpeg's input -ss for a chunk that starts at frame `start_frame` (0-based, in presentation order): halfway
    between that frame and the one before it, so ffmpeg drops every earlier frame and keeps this one, whatever the
    gaps. -ss counts from the file's start time, which ffmpeg adds back. None for the first chunk (no seek)."""
    if start_frame <= 0:
        return None
    return (kept[start_frame - 1] + kept[start_frame]) / 2 - file_start


SEEK_MARGIN = 0.002    # seconds: an old cut point this close to a frame's time is too close to call


def old_chunks_problem(kept: list[float], chunks: list[int], counted: int, vstart: float, fps: float,
                       file_start: float) -> str | None:
    """Whether chunks encoded by MediaMan 1.10 and earlier hold exactly the frames this version would put in them.
    Those releases cut chunk k (first frame b, 0-based among the frames a decoder outputs) at the input seek
    `vstart + (b - 0.5) / fps`, which assumes evenly spaced frames from the video's first packet. The chunk starts on
    frame b exactly when that time falls between frame b - 1 and frame b of the original's real times (`kept`, as
    seek_time uses them); a chunk then holds `chunks[k]` consecutive decoded frames from there. None when every
    finished chunk starts where it should; else why they can't be used."""
    if counted != len(kept):
        return f"they were counted against {counted:,} frames, the original has {len(kept):,}"
    b = 0
    for k, n in enumerate(chunks):
        if n <= 0:
            return f"chunk {k + 1} is empty"
        if b:
            ss = vstart + (b - 0.5) / fps
            lo, hi = kept[b - 1] - file_start, kept[b] - file_start
            if not lo + SEEK_MARGIN < ss < hi - SEEK_MARGIN:
                return (f"chunk {k + 1} was cut at {_clock(ss)}, not between frames {b:,} and {b + 1:,} "
                        f"({_clock(lo)} and {_clock(hi)}): the original's frame times aren't evenly spaced there")
        b += n
        if b > len(kept):
            return f"they hold {b:,} frames, more than the original's {len(kept):,}"
    return None


def timestamps_v2(times: list[float], shift: float = 0.0) -> str:
    """An mkvmerge timestamp file (format v2): one time in milliseconds per frame, in presentation order."""
    return "# timestamp format v2\n" + "".join(f"{(t + shift) * 1000:.3f}\n" for t in times)


def parse_edges(lines) -> dict[int, tuple[float, float]]:
    """ffprobe `-show_entries packet=stream_index,pts_time -of csv=p=0` output (over some read intervals) →
    {stream index: (first packet's time, last packet's time)}. Packet start times only: Matroska rounds stored
    durations to whole milliseconds, so start + duration isn't exact."""
    out: dict[int, tuple[float, float]] = {}
    for line in lines:
        f = line.strip().strip(",").split(",")
        if len(f) < 2 or f[1] in ("", "N/A"):
            continue
        i, t = int(f[0]), float(f[1])
        lo, hi = out.get(i, (t, t))
        out[i] = (min(lo, t), max(hi, t))
    return out


def _clock(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"


def compare(src_video: list[float], out_video: list[float], src_audio: list[tuple[float, float]],
            out_audio: list[tuple[float, float]], audio_tolerance: list[float] | None = None) -> str | None:
    """None when the new file shows every frame at the original's time and every audio track starts and ends at the
    original's time, all relative to the first frame; else a description of the first difference."""
    if len(out_video) != len(src_video):
        return f"frame count changed ({len(src_video)} → {len(out_video)})"
    if not src_video:
        return "no video frames to compare"
    if len(out_audio) != len(src_audio):
        return f"audio track count changed ({len(src_audio)} → {len(out_audio)})"
    shift = out_video[0] - src_video[0]
    first, worst = None, 0.0
    for i, (a, b) in enumerate(zip(src_video, out_video)):
        d = abs(b - a - shift)
        if d > FRAME_TOLERANCE and first is None:
            first = i
        worst = max(worst, d)
    if first is not None:
        return (f"video timing changed from frame {first + 1:,} ({_clock(src_video[first] - src_video[0])} "
                f"into the film): frames up to {worst * 1000:.0f} ms off")
    tol = audio_tolerance or [AUDIO_TOLERANCE_COPY] * len(src_audio)
    for n, ((s0, s1), (o0, o1), t) in enumerate(zip(src_audio, out_audio, tol)):
        for what, a, b in (("start", s0, o0), ("end", s1, o1)):
            d = (b - a) - shift
            if abs(d) > t:
                return (f"audio track {n + 1} {what} moved {d * 1000:+.0f} ms against the picture "
                        f"(allowed {t * 1000:.1f} ms)")
    return None
