"""Shared camera reader: one stream connection for many readers, closed when idle, snapshot fallback rate-limited."""
import http.server, io, os, socketserver, sys, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_camfeed as cf
cf.IDLE_S = 3.0
fails = 0
def ok(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += 0 if c else 1
from PIL import Image
def jpg(i):
    b = io.BytesIO(); Image.new("RGB", (64, 48), (i % 255, 80, 160)).save(b, "JPEG"); return b.getvalue()
HITS = {"stream": 0, "snap": 0, "open": 0}
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.startswith("/webcam/stream"):
            HITS["stream"] += 1; HITS["open"] += 1
            self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=fr"); self.end_headers()
            try:
                i = 0
                while True:
                    f = jpg(i); i += 1
                    self.wfile.write(b"--fr\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(f) + f + b"\r\n"); self.wfile.flush(); time.sleep(1 / 15)
            except Exception:
                pass
            finally:
                HITS["open"] -= 1
        elif self.path.startswith("/webcam/snapshot") or self.path.startswith("/other/snapshot"):
            HITS["snap"] += 1; f = jpg(1)
            self.send_response(200); self.send_header("Content-Type", "image/jpeg"); self.send_header("Content-Length", str(len(f))); self.end_headers(); self.wfile.write(f)
        else:
            self.send_response(404); self.end_headers()
class S(socketserver.ThreadingMixIn, http.server.HTTPServer): daemon_threads = True
srv = S(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % srv.server_address[1]
ok(cf.stream_url_for(base + "/webcam/snapshot") == base + "/webcam/stream", "camera-streamer snapshot -> stream address")
ok(cf.stream_url_for("http://x/webcam/?action=snapshot") == "http://x/webcam/?action=stream", "ustreamer snapshot -> stream address")
# many readers at 15/s each (2 phones + AI) for 3 s
got = []
def reader():
    for _ in range(45):
        got.append(cf.get(base + "/webcam/snapshot")); time.sleep(1 / 15)
ts = [threading.Thread(target=reader) for _ in range(3)]
[t.start() for t in ts]; [t.join() for t in ts]
ok(all(got) and len(got) == 135, "135 pictures served to 3 readers")
ok(HITS["stream"] == 1 and HITS["snap"] == 0, "the camera saw ONE stream connection and no snapshots (stream=%d snap=%d)" % (HITS["stream"], HITS["snap"]))
ok(len(set(got)) > 20, "pictures are live (%d different frames)" % len(set(got)))
time.sleep(cf.IDLE_S + 2.5)
ok(HITS["open"] == 0, "nobody asking for %ds: the stream is closed, camera left alone" % cf.IDLE_S)
ok(cf.get(base + "/webcam/snapshot") and HITS["stream"] == 2, "reopens on the next request")
# no stream available: snapshot fallback, at most 2 per second for the service
time.sleep(cf.IDLE_S + 2.5); HITS["snap"] = 0
t0 = time.time(); n = 0
while time.time() - t0 < 2.0:
    cf.get(base + "/other/snapshot"); n += 1
ok(n > 20 and HITS["snap"] <= 5, "fallback snapshots rate-limited: %d requests -> %d snapshots in 2 s" % (n, HITS["snap"]))
print("camfeed: %d failed" % fails); os._exit(1 if fails else 0)
