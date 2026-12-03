from app import timing

FPS = 24000 / 1001


def frames(n, gaps=None, start=0.0):
    """n frame times at 23.976 fps from `start`; gaps: {frame index: frames missing just before it}."""
    out, t = [], start
    for i in range(n):
        t += (gaps or {}).get(i, 0) / FPS
        out.append(round(t, 3))          # Matroska keeps milliseconds
        t += 1 / FPS
    return out


def test_parse_packets_sorts_into_presentation_order():
    times, sizes = timing.parse_packets(["0.000,10", "0.125,9", "0.042,8", "0.083,7", ""])
    assert times == [0.0, 0.042, 0.083, 0.125] and sizes == [10, 9, 8, 7]


def test_parse_packets_refuses_missing_timestamps():
    try:
        timing.parse_packets(["0.000,10", "N/A,9"])
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_kept_times_drop_the_earliest_undecodable_frames():
    assert timing.kept_times([0.0, 0.042, 0.083, 0.125], 2) == [0.083, 0.125]
    assert timing.kept_times([0.0, 0.042], 0) == [0.0, 0.042]


def test_seek_lands_between_frames_even_after_a_gap():
    kept = frames(10, gaps={5: 3})          # three frames missing before frame 5
    assert timing.seek_time(kept, 0, 0.0) is None
    ss = timing.seek_time(kept, 6, 0.0)
    assert kept[5] < ss < kept[6]
    # the old even-spacing seek for frame 6 would land before frame 5's real time: one frame too early
    assert (6 - 0.5) / FPS < kept[5]
    # the file start (e.g. audio starting before video) is taken off, as ffmpeg adds it back
    assert abs(timing.seek_time(kept, 6, -0.021) - (ss + 0.021)) < 1e-9


def test_timestamps_v2_file():
    txt = timing.timestamps_v2([0.0, 0.042, 0.083], shift=0.006)
    assert txt.splitlines() == ["# timestamp format v2", "6.000", "48.000", "89.000"]


def test_parse_edges():
    e = timing.parse_edges(["1,0.000", "2,-0.006", "1,9.968", "2,9.990", "1,N/A"])
    assert e[1] == (0.0, 9.968) and e[2] == (-0.006, 9.990)


def test_compare_accepts_identical_timing_with_an_overall_shift():
    src = frames(500, gaps={120: 3, 300: 2})
    out = [round(t + 0.015, 3) for t in src]        # everything 15 ms later, audio too
    assert timing.compare(src, out, [(0.0, 20.0)], [(0.015, 20.015)]) is None


def test_compare_catches_collapsed_gaps():
    src = frames(500, gaps={120: 3})
    even = frames(500)                              # what default-duration muxing used to produce
    p = timing.compare(src, even, [(0.0, 20.0)], [(0.0, 20.0)])
    assert p and p.startswith("video timing changed from frame 121 (0:00:05.130 into the film)")
    assert "up to 125 ms off" in p or "up to 126 ms off" in p


def test_compare_catches_audio_moved_against_the_picture():
    src = frames(500)
    out = list(src)
    p = timing.compare(src, out, [(-0.006, 20.0)], [(0.0, 20.006)])
    assert p and "audio track 1 start moved +6 ms" in p
    # a re-encoded track may differ by a little encoder padding
    assert timing.compare(src, out, [(0.0, 20.0)], [(0.005, 20.03)], [timing.AUDIO_TOLERANCE_REENCODED]) is None


def test_compare_catches_frame_and_track_count_changes():
    src = frames(100)
    assert "frame count changed (100 → 99)" in timing.compare(src, src[:99], [], [])
    assert "audio track count changed" in timing.compare(src, src, [(0, 4)], [])


FPS = 24000 / 1001


def _ms(times):
    return [round(t, 3) for t in times]        # Matroska keeps milliseconds


def test_old_chunks_kept_when_frames_are_evenly_spaced():
    kept = _ms([i / FPS for i in range(1000)])
    assert timing.old_chunks_problem(kept, [288, 288, 288], 1000, 0.0, FPS, 0.0) is None


def test_old_chunks_kept_with_a_file_start_offset():
    # video and file both start at 10 s (a cut with timestamps kept): -ss counts from the file's start
    kept = _ms([10 + i / FPS for i in range(1000)])
    assert timing.old_chunks_problem(kept, [288, 288], 1000, 0.0, FPS, 10.0) is None


def test_old_chunks_refused_after_a_gap():
    times = [i / FPS for i in range(1000)]
    kept = _ms(times[:100] + times[101:] + [1000 / FPS])     # one frame's time missing at frame 100
    why = timing.old_chunks_problem(kept, [288, 288], 1000, 0.0, FPS, 0.0)
    assert why and "chunk 2" in why and "evenly spaced" in why


def test_old_chunks_fine_when_the_gap_comes_after_them():
    times = [i / FPS for i in range(1001)]
    kept = _ms(times[:700] + times[701:])                   # gap after the finished chunks' last cut point
    assert timing.old_chunks_problem(kept, [288, 288], 1000, 0.0, FPS, 0.0) is None


def test_old_chunks_refused_when_undecodable_frames_moved_the_cut_points():
    # 1.10 measured from the first packet (vstart 0), but the first 3 frames can't be decoded: frame 0 is at 3 frames
    kept = _ms([(i + 3) / FPS for i in range(1000)])
    assert timing.old_chunks_problem(kept, [288, 288], 1000, 0.0, FPS, 0.0)


def test_old_chunks_refused_when_counted_differently_or_too_long():
    kept = _ms([i / FPS for i in range(500)])
    assert "counted" in timing.old_chunks_problem(kept, [288], 499, 0.0, FPS, 0.0)
    assert "more than" in timing.old_chunks_problem(kept, [288, 288], 500, 0.0, FPS, 0.0)
    assert "empty" in timing.old_chunks_problem(kept, [288, 0], 500, 0.0, FPS, 0.0)


def test_old_chunks_kept_when_the_video_starts_late():
    # video starts 15 ms after the audio (vstart 0.015 in 1.10's probe): the old cut points include it
    kept = _ms([0.015 + i / FPS for i in range(1000)])
    assert timing.old_chunks_problem(kept, [288, 288], 1000, 0.015, FPS, 0.0) is None
