"""One shared camera reader for all of Fused Guard (AI checks, phone app stream, alert photos).

Asking crowsnest for a snapshot many times a second (the phone stream did, up to 15/s per phone) makes a ribbon
camera's encoder fight the live stream: Fluidd, Mainsail and Fused OS dropped to about one frame a minute.
Instead this opens the camera's MJPEG stream ONCE, like one more viewer, keeps the newest picture, and hands it to
everyone who asks. Nobody asking for 20 s -> the stream is closed, so an idle printer leaves the camera alone.
If the stream can't be read, it falls back to snapshots, at most one every 0.5 s for the whole service.
"""
import logging, threading, time, urllib.request

log = logging.getLogger("fused-camfeed")
IDLE_S = 20.0           # close the stream when nobody asked for a frame this long
SNAP_GAP = 0.5          # fallback: never more than 2 snapshots a second in total
_feeds = {}
_lock = threading.Lock()
_snap_lock = threading.Lock()
_snap_last = [0.0, None, None]      # time, url, bytes


def stream_url_for(snapshot_url):
    """camera-streamer: /snapshot -> /stream ; ustreamer / mjpg-streamer: ?action=snapshot -> ?action=stream."""
    u = snapshot_url or ""
    if "action=snapshot" in u:
        return u.replace("action=snapshot", "action=stream")
    if u.rstrip("/").endswith("/snapshot"):
        return u.rstrip("/")[:-len("snapshot")] + "stream"
    return ""


class Feed(threading.Thread):
    def __init__(self, snapshot_url, opener=None):
        super().__init__(daemon=True, name="fused-camfeed")
        self.snap, self.url = snapshot_url, stream_url_for(snapshot_url)
        self.opener = opener or (lambda u, t: urllib.request.urlopen(u, timeout=t))
        self.jpeg, self.t, self.asked = None, 0.0, time.time()
        self.cond = threading.Condition()
        self.alive, self.failed_t, self.frames = True, 0.0, 0

    def run(self):
        while self.alive and time.time() - self.asked < IDLE_S:
            if not self.url:
                break
            try:
                with self.opener(self.url, 8) as r:
                    buf = b""
                    rd = getattr(r, "read1", None) or r.read      # read1: what has arrived, no waiting for 32 KB
                    while self.alive and time.time() - self.asked < IDLE_S:
                        chunk = rd(65536)
                        if not chunk:
                            break
                        buf += chunk
                        while True:                      # newest complete JPEG in the buffer
                            s = buf.find(b"\xff\xd8")
                            if s < 0:
                                buf = buf[-1:]; break
                            e = buf.find(b"\xff\xd9", s + 2)
                            if e < 0:
                                buf = buf[s:]; break
                            with self.cond:
                                self.jpeg, self.t = buf[s:e + 2], time.time(); self.frames += 1
                                self.cond.notify_all()
                            buf = buf[e + 2:]
                        if len(buf) > 4_000_000:
                            buf = b""
            except Exception as e:
                log.debug("stream %s: %s", self.url, e)
                self.failed_t = time.time()
                if not self.frames:
                    break                                    # no stream here (WebRTC-only, 404): snapshots instead
                time.sleep(2)
        self.alive = False
        with self.cond:
            self.cond.notify_all()

    def latest(self, max_age, wait):
        self.asked = time.time()
        with self.cond:
            if self.jpeg and time.time() - self.t <= max_age:
                return self.jpeg
            self.cond.wait_for(lambda: (self.jpeg and time.time() - self.t <= max_age) or not self.alive, timeout=wait)
            return self.jpeg if self.jpeg and time.time() - self.t <= max_age else None


def _snapshot(url, timeout, opener=None):
    """Fallback snapshot, shared and rate-limited across the whole service."""
    with _snap_lock:
        if _snap_last[1] == url and time.time() - _snap_last[0] < SNAP_GAP and _snap_last[2]:
            return _snap_last[2]
        op = opener or (lambda u, t: urllib.request.urlopen(u, timeout=t))
        with op(url, timeout) as r:
            img = r.read(4_000_000)
        _snap_last[:] = [time.time(), url, img]
        return img


def get(snapshot_url, max_age=1.5, wait=6.0, opener=None):
    """Newest camera picture (JPEG bytes) for this camera. Raises if there is none."""
    if not snapshot_url:
        raise RuntimeError("no camera configured")
    with _lock:
        f = _feeds.get(snapshot_url)
        if f is not None and not f.alive and not f.frames and time.time() - f.failed_t < 60:
            return _snapshot(snapshot_url, timeout=6, opener=opener)        # stream didn't work a moment ago
        if f is None or not f.alive:
            f = Feed(snapshot_url, opener)
            _feeds[snapshot_url] = f
            if f.url:
                f.start()
            else:
                f.alive = False
    if f.alive or f.url:
        j = f.latest(max_age, wait if f.frames == 0 else min(wait, 2.0))
        if j:
            return j
    return _snapshot(snapshot_url, timeout=6, opener=opener)


def stats():
    return {u: {"open": f.alive, "frames": f.frames, "age": round(time.time() - f.t, 1) if f.t else None} for u, f in _feeds.items()}
