#!/usr/bin/env python3
"""clip-watcher: record a live Twitch stream, watch chat, cut 9:16 clips on chat spikes.

Pipeline
  recorder : streamlink --stdout | ffmpeg -f segment  ->  rec/<ch>_<unix>.ts  (10 s chunks)
  chat     : anonymous IRC (justinfan) -> message counts in 10 s buckets
  detector : spike = count >= mult * median(last 3 min) and count >= --min
  cutter   : concat the chunks covering [spike-20s, spike+10s] -> crop 9:16 -> clips/*.mp4
  whisper  : one background worker, model loaded once -> clips/*.srt

Why chunks named by wall-clock time instead of one big .ts?  Twitch ad breaks are
filtered out by streamlink and stream hiccups restart the recorder, so a single
file's timeline drifts away from the chat clock.  Chunk names are stamped with the
same clock the chat timestamps use, so "chat spiked at T" maps straight to video.
"""
import argparse
import os
import queue
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

IRC_HOST, IRC_PORT = "irc.chat.twitch.tv", 6667
SEG_RE = re.compile(r"_(\d{10})\.ts$")
stop = threading.Event()


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


# ---------------------------------------------------------------- recorder
def recorder(a):
    """Keep streamlink -> ffmpeg segmenter running until we're told to stop."""
    a.rec.mkdir(parents=True, exist_ok=True)
    pattern = str(a.rec / f"{a.channel}_%s.ts")  # %s = unix epoch seconds
    while not stop.is_set():
        sl = subprocess.Popen(
            ["streamlink", "--stdout", "--loglevel", "warning",
             f"https://twitch.tv/{a.channel}", a.quality],
            stdout=subprocess.PIPE)
        ff = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-map", "0", "-c", "copy", "-f", "segment",
             "-segment_time", str(a.seg), "-reset_timestamps", "1",
             "-strftime", "1", pattern],
            stdin=sl.stdout)
        sl.stdout.close()
        log(f"recorder: started ({a.quality})")
        while not stop.is_set() and sl.poll() is None:
            time.sleep(1)
        for p in (sl, ff):
            if p.poll() is None:
                p.terminate()
        for p in (sl, ff):
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        if not stop.is_set():
            log("recorder: stream ended or offline, retrying in 30 s")
            stop.wait(30)


def segments(a):
    """Sorted [(start_epoch, path)] of finished-or-growing chunks."""
    out = []
    for p in a.rec.glob(f"{a.channel}_*.ts"):
        m = SEG_RE.search(p.name)
        if m:
            out.append((int(m.group(1)), p))
    return sorted(out)


def prune(a):
    if a.keep_min <= 0:
        return
    cutoff = time.time() - a.keep_min * 60
    for t, p in segments(a)[:-2]:
        if t < cutoff:
            p.unlink(missing_ok=True)


# ---------------------------------------------------------------- chat
def chat(a, counts, lock):
    """Count PRIVMSGs per bucket index (epoch // bucket). Reconnects forever."""
    while not stop.is_set():
        try:
            s = socket.create_connection((a.irc_host, a.irc_port), timeout=15)
            s.settimeout(300)  # Twitch PINGs ~every 5 min
            s.sendall(f"NICK justinfan{12345 + os.getpid() % 50000}\r\n"
                      f"JOIN #{a.channel}\r\n".encode())
            log(f"chat: connected to #{a.channel}")
            buf = b""
            while not stop.is_set():
                data = s.recv(65536)
                if not data:
                    raise ConnectionError("server closed connection")
                buf += data
                *lines, buf = buf.split(b"\r\n")
                for line in lines:
                    if line.startswith(b"PING"):
                        s.sendall(b"PONG" + line[4:] + b"\r\n")
                    elif b" PRIVMSG #" in line:
                        b_idx = int(time.time()) // a.bucket
                        with lock:
                            counts[b_idx] = counts.get(b_idx, 0) + 1
                    elif b" RECONNECT" in line:
                        raise ConnectionError("server asked to reconnect")
        except (OSError, ConnectionError) as e:
            if not stop.is_set():
                log(f"chat: {e}; reconnecting in 5 s")
                stop.wait(5)


# ---------------------------------------------------------------- detector
class Detector:
    def __init__(self, a):
        self.a = a
        self.hist = deque(maxlen=max(1, a.window // a.bucket))
        self.last_clip_t = 0.0

    def feed(self, bucket_start, n):
        """Return True if this bucket is a spike that should be clipped."""
        a, hist = self.a, self.hist
        warm = len(hist) >= hist.maxlen // 2  # need ~90 s of baseline
        med = statistics.median(hist) if hist else 0
        hist.append(n)
        if not warm:
            return False, med
        spike = n >= a.min and n >= a.mult * med
        # one clip per moment: skip spikes inside the previous clip's window
        if spike and bucket_start - self.last_clip_t < a.before + a.after:
            return False, med
        if spike:
            self.last_clip_t = bucket_start
        return spike, med


def detector_loop(a, counts, lock, cut_q):
    det = Detector(a)
    cur = int(time.time()) // a.bucket
    while not stop.is_set():
        # wake just after the current bucket closes
        stop.wait(max(0, (cur + 1) * a.bucket + 0.5 - time.time()))
        now_idx = int(time.time()) // a.bucket
        while cur < now_idx:
            with lock:
                n = counts.pop(cur, 0)
            start = cur * a.bucket
            spike, med = det.feed(start, n)
            if a.verbose or spike:
                log(f"bucket {time.strftime('%H:%M:%S', time.localtime(start))}"
                    f"  msgs={n:<4} median={med:<5g}{'  << SPIKE' if spike else ''}")
            if spike:
                cut_q.put((start, n))
            cur += 1
        prune(a)


# ---------------------------------------------------------------- cutter
def cut(a, spike_t, n):
    t0, t1 = spike_t - a.before, spike_t + a.after
    # wait until a chunk *after* t1 exists, i.e. t1 is on disk and that chunk is closed
    deadline = time.time() + a.after + 4 * a.seg + 30
    while time.time() < deadline and not stop.is_set():
        if any(t > t1 for t, _ in segments(a)):
            break
        time.sleep(2)
    segs = segments(a)
    first = [s for s in segs if s[0] <= t0]
    use = ([first[-1]] if first else []) + [s for s in segs if t0 < s[0] <= t1]
    if not use:
        log(f"cut: no recording covers {time.ctime(spike_t)} (stream not recorded yet?)")
        return None
    base = use[0][0]
    ss = max(0, t0 - base)
    dur = t1 - max(t0, base)
    name = time.strftime(f"{a.channel}_%Y%m%d-%H%M%S", time.localtime(spike_t)) + f"_{n}msgs"
    out = a.clips / f"{name}.mp4"
    lst = a.clips / f".{name}.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for _, p in use))
    vf = ("crop='min(iw,ih*9/16)':ih,scale=1080:1920:force_original_aspect_ratio=decrease,"
          "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "concat", "-safe", "0", "-i", str(lst),
           "-ss", f"{ss}", "-t", f"{dur}", "-vf", vf,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd)
    lst.unlink(missing_ok=True)
    if r.returncode or not out.exists():
        log(f"cut: ffmpeg failed for {name}")
        return None
    log(f"clip: {out}  ({dur:g}s{', short: recording started late' if base > t0 else ''})")
    return out


def cut_job(a, t, n, srt_q):
    clip = cut(a, t, n)
    if clip and not a.no_whisper:
        srt_q.put(clip)


def cutter_loop(a, cut_q, srt_q):
    while not stop.is_set():
        try:
            t, n = cut_q.get(timeout=1)
        except queue.Empty:
            continue
        threading.Thread(target=cut_job, args=(a, t, n, srt_q), daemon=True).start()


# ---------------------------------------------------------------- whisper
def whisper_loop(a, srt_q):
    model = None
    while not stop.is_set() or not srt_q.empty():
        try:
            clip = srt_q.get(timeout=1)
        except queue.Empty:
            continue
        try:
            import whisper
            from whisper.utils import get_writer
            if model is None:
                log(f"whisper: loading '{a.model}' model (first clip only)")
                model = whisper.load_model(a.model)
            res = model.transcribe(str(clip), language=a.lang, fp16=False)
            get_writer("srt", str(a.clips))(res, str(clip))
            log(f"srt : {clip.with_suffix('.srt')}")
        except Exception as e:  # never let a transcription kill the watcher
            log(f"whisper: failed on {clip.name}: {e}")


# ---------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description="Clip Twitch chat spikes into 9:16 shorts.")
    p.add_argument("channel")
    p.add_argument("--min", type=int, default=15, help="min msgs per bucket for a spike (quiet chats: 5)")
    p.add_argument("--mult", type=float, default=2.5, help="spike = mult x rolling median")
    p.add_argument("--bucket", type=int, default=10, help="seconds per bucket")
    p.add_argument("--window", type=int, default=180, help="median window, seconds")
    p.add_argument("--before", type=int, default=20)
    p.add_argument("--after", type=int, default=10)
    p.add_argument("--quality", default="best")
    p.add_argument("--model", default="base", help="whisper model: tiny|base|small|medium|large")
    p.add_argument("--lang", default=None, help="force whisper language, e.g. en")
    p.add_argument("--keep-min", type=int, default=0, help="delete rec/ chunks older than N min (0 = keep)")
    p.add_argument("--rec", type=Path, default=Path("rec"))
    p.add_argument("--clips", type=Path, default=Path("clips"))
    p.add_argument("--seg", type=int, default=10, help="recording chunk length, seconds")
    p.add_argument("--no-record", action="store_true", help="chat only (testing)")
    p.add_argument("--no-whisper", action="store_true")
    p.add_argument("--irc-host", default=IRC_HOST)
    p.add_argument("--irc-port", type=int, default=IRC_PORT)
    p.add_argument("-v", "--verbose", action="store_true", help="print every bucket")
    a = p.parse_args()
    a.channel = a.channel.lower().lstrip("#")
    a.clips.mkdir(parents=True, exist_ok=True)
    a.rec.mkdir(parents=True, exist_ok=True)

    need = ["ffmpeg"] + ([] if a.no_record else ["streamlink"])
    missing = [x for x in need if not shutil.which(x)]
    if missing:
        sys.exit(f"missing: {', '.join(missing)}  (install ffmpeg; pip install streamlink openai-whisper)")

    counts, lock = {}, threading.Lock()
    cut_q, srt_q = queue.Queue(), queue.Queue()
    workers = [threading.Thread(target=chat, args=(a, counts, lock), daemon=True),
               threading.Thread(target=detector_loop, args=(a, counts, lock, cut_q), daemon=True),
               threading.Thread(target=cutter_loop, args=(a, cut_q, srt_q), daemon=True)]
    if not a.no_record:
        workers.append(threading.Thread(target=recorder, args=(a,), daemon=True))
    if not a.no_whisper:
        workers.append(threading.Thread(target=whisper_loop, args=(a, srt_q), daemon=True))
    for w in workers:
        w.start()

    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    log(f"watching #{a.channel}: spike = {a.mult}x median of last {a.window}s and >= {a.min} msgs "
        f"per {a.bucket}s; clips -{a.before}s/+{a.after}s -> {a.clips}/  (Ctrl-C to stop)")
    try:
        while not stop.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    stop.set()
    log("stopping…")
    time.sleep(2)


if __name__ == "__main__":
    main()
