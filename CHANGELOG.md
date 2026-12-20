# Changelog

All notable changes to MediaMan. Versions follow [semantic versioning](https://semver.org/).

## 1.12.0 — 2026-12-20

- 3D films get their own library. New setting Settings → Folders → *3D Movies library*: the folder of a
  Jellyfin 3D movies library. A film is 3D when its file or folder name says so (3D with HSBS, FSBS,
  H-SBS, Half-SBS, SBS, HTAB, FTAB, Half-OU, MVC, BD3D, …) or when the file is flagged side by side or top
  and bottom, or holds a Blu-ray 3D (MVC) stream; a plain "3D" in a title doesn't count. Scans and imports
  put 3D films there as `Title (Year) [tmdbid-N]/Title (Year).3D.FSBS.mkv`, the tag Jellyfin reads to play
  them in 3D, and move 2D films out of it into Movies. The 3D words come out of the title ("Guardians of
  the Galaxy 3D SBS" is looked up as "Guardians of the Galaxy"). Without the setting, 3D films stay in
  Movies, still tagged.
- 3D films are never transcoded, not even with Force: an MVC encode keeps only the left eye, and a
  side-by-side one loses its 3D flag. Before, a 3D file was treated like any other.

## 1.11.2 — 2026-12-07

- Free space in the Overview's Folders card uses the same size format as everywhere else (3.6 TB free rather
  than 3714 GB free). Sizes of 100 or more in a unit no longer show a decimal (850 GB, not 850.0 GB).

## 1.11.1 — 2026-12-07

- The Overview's *Completed* and *Space saved* totals are kept when you clear finished jobs from the queue.
  They used to be worked out from the jobs still in the list, so *Clear finished* set them back to zero.
- *Settings → Transcoding totals* shows them and has a *Reset totals* button to start counting again from zero.
  Resetting doesn't change any files or the job list.
- Downloads whose torrent has been removed from the downloads folder now leave the Downloads list by themselves:
  ones still waiting at once, imported, ignored and video-less ones a day after they last changed. Downloads
  whose torrent is still there stay listed, since that entry is how MediaMan knows it already imported them,
  and ones that need review or failed stay until you deal with them. Nothing is forgotten while the
  downloads folder looks empty, in case its share isn't mounted.

## 1.11.0 — 2026-12-03

- Fixes chunked encodes of files whose frame times have gaps. Some disc remuxes skip a few frames' worth of
  time here and there (and a few skip seconds). Chunks were cut at evenly spaced times, so after a gap
  each chunk started a frame early and repeated one; the frame-count check caught it, but only after the
  whole encode (*Thor: Ragnarok* and *Rogue One* failed this way with 2 and 9 extra frames). Chunks are now
  cut at the original's real frame times, read in the same pass that counts the frames.
- The new video keeps the original's frame times instead of getting evenly spaced ones. Evenly spaced
  times close any gap in the original, which would move the picture ahead of the sound from that point
  on. This applies to chunked encodes and to the single-pass Dolby Vision and HDR10+ route. It also keeps
  a video that starts slightly after the audio (or after frames that can't be decoded) where it was,
  where it used to start at zero.
- Single-pass encodes (GPU, variable frame rate, AV1 Dolby Vision) keep each frame's own time. ffmpeg used
  to round frame times to its idea of the frame rate, which drifts when a file's nominal rate isn't exact
  and could move the picture a few milliseconds against the sound.
- New check before an original is replaced: every frame's time, and the start and end of every audio
  track, must match the original's relative to each other (frames within 1 ms, audio within 3 ms, or
  40 ms for audio converted to E-AC-3). Any difference fails the job and keeps the original, with the first mistimed frame in the
  message. The frame-count mismatch of a chunked encode now fails right after the chunks are joined.
- A chunked encode interrupted under an earlier version keeps its finished chunks when the original's frame
  times show each one starts on the frame this version would start it on (true for any film without gaps
  before the last finished chunk). Otherwise it starts again from the beginning, and the log says why.
- Retry on a job that was cancelled while it waited in the queue now runs it. Before, the job stayed
  marked as cancelled in the running app until it restarted, so it stopped at its first step and failed
  with "sample extraction failed: cancelled".

## 1.10.0 — 2026-11-26

- New setting, Settings → Transcoding → *Queue order*. *added* (the default) keeps the order files were
  queued in. *savings* runs the files that free the most space per hour first: files headed for AV1 before
  those that need HEVC (Dolby Vision and HDR10+), which on the CPU save about a third as much per hour,
  and the biggest first within each group. A job's own priority still comes first, new imports are ranked
  from their import assessment, and the Transcode tab lists the queue in the order it will run.
- Quieter log: a running encode logs its first size projection, then only changes of 3 points or more.
  A warning or error that repeats (an unreachable service polled every minute) is written once, then at
  most hourly with a count, so it can't push everything else out of the kept rows.
- The bitrate-based "~90% smaller" guess is gone from the library and the queue: it said about 90% for
  nearly every 4K film while results ranged from 5% to 91%. A job shows its saving once the quality search
  has predicted it from real sample encodes.

## 1.9.0 — 2026-11-17

- Files that won't save enough are now skipped early instead of after a whole encode. Grainy older films
  often need a low CRF to reach the quality target and end up barely smaller, which used to cost 5–15
  hours each before the final size check threw the result away. MediaMan now predicts the size twice:
  after the quality search, from how much its samples shrank at the chosen CRF, and during a chunked
  encode, from the finished chunks against the exact source bytes they came from. A file is skipped only
  when the prediction misses the minimum saving by a margin (3 points after the search, narrowing from
  about 3.5 to half a point as the encode goes on), so borderline files still get the exact check. Early
  skips are reported and remembered like other skips; Force turns the predictions off.
- The job's size estimate now comes from the quality search instead of the source bitrate, which
  claimed about 90% for nearly every 4K film. The Log tab shows each prediction.

## 1.8.8 — 2026-11-17

- Fixed: a restart or app update lost the time a running job had spent in its current step, so a job
  interrupted mid-encode showed no encoding time from before the restart. The step times of running jobs
  are now saved when MediaMan is stopped.

## 1.8.7 — 2026-11-17

- Fixed: a job that resumed mid-encode after a restart or update recorded no time for its *Encoding* step,
  so its step times left the encode out. Jobs that start fresh were not affected.
- The end-to-end check no longer fails now and then when its short test file finishes encoding before
  the check gets to interrupt it.

## 1.8.6 — 2026-11-14

- Fixed: a false *conflict* in the library when TMDb capitalises a title differently from your folder (TMDb's
  "GoodFellas" in a "Goodfellas (1990)" folder). Inside an existing folder, file names now follow the folder's
  spelling when the two differ only in capitalisation. And on a case-insensitive dataset (usual for SMB
  shares) a rename that only changes capitalisation is done as a rename instead of being reported as
  *destination exists*. A hardlinked import is still recognised as already in the library.

## 1.8.5 — 2026-11-13

- The next file starts encoding as soon as the current one's encoding is done, instead of waiting through
  its last steps (joining the chunks, Dolby Vision or HDR10+ metadata, audio and subtitles, the final file,
  the check), which mostly copy files and leave the CPU idle. At most one file finishes per parallel job,
  and the free-space check counts the space a finishing file still needs. It can be turned off in
  Settings → Transcoding (*Start the next file while one finishes*).
- Finished jobs show how long each step took, including time before a restart.

## 1.8.4 — 2026-11-12

- Jellyfin updates are no longer lost when Jellyfin can't be reached (a restart, an update, a certificate
  problem): the changed files are kept, also across a MediaMan restart, and sent once it's back, retrying
  after 1 minute and then less often (up to every 30 minutes). An outage logs one warning, and a note when
  it has caught up.

## 1.8.3 — 2026-11-12

- Fixed: some Dolby Vision profile 7 discs (with the enhancement layer stored as Matroska block additions)
  failed on their first chunk, because ffmpeg couldn't hand their metadata to x265. The Dolby Vision
  metadata is now read from the original with `dovi_tool`, converted to profile 8.1 and added to the new
  video frame for frame; RPUs for undecodable leading frames are dropped, and any other mismatch fails the
  job with the original kept. Bitrate limits are unchanged. A Dolby Vision job in progress when this is
  installed starts over.
- The transcode queue shows which step a job is on (for example *Step 2 of 7 · Counting frames*), that
  step's own progress (from how much of the file has been read, or the quality-search test) and time, and the
  full list of steps. Steps that read a big file (joining the chunks, adding metadata, writing the final
  file, the final check) also show how much has been read, the read speed and the time left.
- Error messages lead with the tool's actual error line instead of a cut-off tail.
- Fixed: calls to a Jellyfin server that doesn't send its intermediate certificate (common when Jellyfin
  serves a .pfx) failed with *unable to get local issuer certificate*, so lookups and library updates
  stopped. MediaMan now fetches the missing certificates from the address in the server's certificate, as
  browsers do, and keeps them in /config. The chain must still end at a trusted root. A check that still
  fails is explained in plain words.
- qBittorrent connection blips (a slow TLS handshake, a DNS hiccup) are no longer logged: the next poll
  retries, and only a problem lasting 3 minutes is logged, with a note when it's reachable again. A
  rejected login is still logged at once. Connections get 20 seconds instead of 10.
- Overview and the Transcode queue warn when the app's CPU or memory limits are too low for 4K transcodes,
  say how much to give it, and point to where TrueNAS sets them (*Apps → MediaMan → Edit → Resources
  Configuration*).
- The setup wizard offers to create the Movies, Shows and downloads folders when they don't exist yet (as
  on a new install with an empty Media storage), and the folder picker has a *New folder…* button. Both
  only work inside the folders mounted into MediaMan.
- MediaMan is in the TrueNAS apps catalog: the README covers installing it from there (including
  switching Media Storage to a Host Path for an existing library), with the YAML install as the alternative.

## 1.8.2 — 2026-11-12

- Copies into the library show live progress: the Downloads page shows a progress bar on the download being
  copied (size, percentage, speed, time left), and Overview shows it on the downloads card. Moves between
  datasets show the same way. Speed and time left are measured over the last 10 seconds, so they settle to
  the disks' real speed instead of the burst at the start.

## 1.8.1 — 2026-11-10

- Fixed: HEVC transcodes (Dolby Vision and HDR10+ titles) dropped the HDR10 light levels (MaxCLL/MaxFALL)
  when the source kept them only in the Matroska container, as many disc remuxes do. They're now passed
  to x265 explicitly, as they already were for AV1.
- The check before a file is replaced now also refuses a result that lost the source's light levels.

## 1.8.0 — 2026-11-09

First public release.

- About section in Settings (version, license, source code, changelog, issues, and a Buy Me a Coffee
  link); Support section in the README.
- The README describes any download client (qBittorrent optional), Emby's shared layout, English folder
  names, and which hardware encoders are untested. `truenas/mediaman.yaml` installs the published image
  (`ghcr.io/mjwaters1985/mediaman`) instead of building on the NAS.
- Screenshots in `docs/screenshots/` (taken from a demo library of open-licence and public-domain
  titles; `tools/make-demo-library.sh` recreates it).
- New app icon: a blue gear with a gold ring around a bold "M" (SVG master plus 512 px, home-screen and
  browser-tab PNGs).
- First-run setup wizard: folders (with the folder picker and a write check), Jellyfin and qBittorrent
  (with Test buttons), automation and safety settings, and an optional password. The downloads watcher
  waits until it's finished or skipped. Existing installs skip it.
- New installs expect one Media mount at `/media` holding the library and downloads (so imports can
  hardlink); existing installs keep their folder settings.
- Licensed under GPL-3.0-or-later; the README lists the tools bundled in the image with their licenses.
- GitHub Actions: tests run on every push; a version tag builds, tests and publishes the image to
  `ghcr.io`.

## 1.7.2 — 2026-11-09

- A job that turns out to be skipped (for example after a Dolby Vision setting change mid-film) deletes
  the work files an earlier run left behind.
- The daily clean-up removes transcode work folders that no waiting job will use and that haven't
  changed for 2 days.

## 1.7.1 — 2026-11-09

- The two confidence thresholds are plain-language choices: *Rename library files automatically* and
  *Import downloads automatically*.
- Fixed: "never import automatically" wasn't possible (a threshold of 0 was treated as 75%).

## 1.7.0 — 2026-11-09

- Encoder threads follow the CPU limit TrueNAS gives the app, not the host's core count. The AV1
  encoder's parallelism is capped to fit half the memory limit (it used up to 18 GB at 4K on 24 threads).
- Encoders run at low CPU and disk priority (*Encoder priority*, default *low*).
- Dolby Vision profile 7 files are identified as FEL or MEL. New *mel_only* policy leaves FEL films
  alone, because converting drops their full enhancement layer.
- Jellyfin is told which files changed instead of rescanning the whole library; MediaMan's paths are
  translated to Jellyfin's.
- With no GPU configured, the one whose encoders work is chosen at startup.
- New-install defaults: Keep originals on, transcoding imports off, Dolby Vision *mel_only*. Existing
  installs keep their settings.

## 1.6.0 — 2026-11-09

- More Movies and TV folders, for libraries spread over several pools or datasets. A title goes to the
  folder that already has it; a series is never split.
- Free-space checks before copying into a dataset and before a transcode.
- Keep originals works when a film sits on its own dataset.
- Hardlink fallbacks are logged with the reason (e.g. different datasets).
- Reliable log pruning and a daily clean-up of expired lookups and stale file records.

## 1.5.0 — 2026-11-09

- Folder picker (*Browse…*) for the folder settings, limited to the folders mounted into MediaMan.

## 1.4.0 — 2026-11-09

- Web UI password set from Settings, stored as a salted scrypt hash. `MEDIAMAN_PASSWORD` is no longer
  used.
- Changes requested by other websites (cross-site requests) are refused.
- *Resume transcoding after a restart* setting: when off, the queue comes back paused.

## 1.3.0 — 2026-11-09

- Title lookups go through Jellyfin's TMDb search, so MediaMan no longer needs its own TMDb key.

## 1.2.3 — 2026-11-09

- An encoder that stops producing frames for 10 minutes (an ffmpeg/SVT-AV1 deadlock) is stopped and
  the chunk retried.

## 1.2.2 — 2026-11-08

- Encoders killed by the system (usually out of memory) are reported as such instead of with their
  start-up banner.
- End-to-end check of chunked encodes added to the repository.

## 1.2.1 — 2026-11-08

- Dolby Vision output is rewritten as a true profile 8.1 with `dovi_tool`; the output check requires
  profile 8.

## 1.2.0 — 2026-11-08

- CPU encodes of constant-frame-rate video run in 2-minute chunks and resume after a restart.
- *Pause queue* also freezes the running encode, and the pause survives restarts.
- Source frames are counted instead of trusting statistics tags, which can be stale.

## 1.1.3 — 2026-11-08

- Only the server requeues interrupted jobs; other processes opening the database no longer restart
  running encodes.

## 1.1.2 — 2026-11-08

- Files aren't renamed while they're being transcoded; the Library shows each file's queue state.

## 1.1.1 — 2026-11-08

- Transcodes skipped for too little savings are remembered and not queued again.

## 1.1.0 — 2026-11-08

- First version in this repository: library scanning and Jellyfin-style renaming, automatic import of
  finished downloads, and a hardware-aware transcode queue (AV1 for SDR/HDR10, HEVC for Dolby Vision
  and HDR10+, VMAF quality targeting).
