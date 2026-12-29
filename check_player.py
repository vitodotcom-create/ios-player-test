"""Open a page in iPhone simulator Safari and report how its player behaves."""
import base64
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

DRIVER = "http://localhost:4444"
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"

# Query strings are dropped: they may hold tokens, and public logs are public.
PROBE = """
const clean = u => (u || '').split('?')[0];
const v = document.createElement('video');
return {
  page: clean(location.href),
  MSE: 'MediaSource' in window,
  MMS: 'ManagedMediaSource' in window,
  WebRTC: 'RTCPeerConnection' in window,
  nativeHLS: v.canPlayType('application/vnd.apple.mpegurl'),
  videos: [...document.querySelectorAll('video')].map(v => ({
    src: clean(v.currentSrc), time: v.currentTime, paused: v.paused,
    readyState: v.readyState, error: v.error && v.error.code
  })),
  m3u8: [...new Set(performance.getEntriesByType('resource')
    .map(e => clean(e.name)).filter(u => u.includes('.m3u8')))]
};
"""
PLAY = """
document.querySelectorAll('video').forEach(v => {
  v.muted = true; v.playsInline = true;
  const p = v.play(); if (p) p.catch(() => {});
});
"""

# Self-test page: plays a public Apple stream and posts its own report back,
# so it works even when safaridriver cannot attach to the simulator.
STREAM = ("https://devstreaming-cdn.apple.com/videos/streaming/examples/"
          "img_bipbop_adv_example_fmp4/master.m3u8")
SELF_TEST = """<!DOCTYPE html><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<script src="https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js"></script>
<body><pre id="out">testing...</pre><script>
const URL_ = "%STREAM%";
const native = document.createElement('video').canPlayType('application/vnd.apple.mpegurl');
async function play(attach) {
  const v = document.createElement('video');
  v.muted = v.playsInline = v.autoplay = true;
  v.disableRemotePlayback = true;
  v.style.width = '100%';
  document.body.append(v);
  let error = null;
  try { attach(v, e => { error = e; }); } catch (e) { error = String(e); }
  v.play().catch(() => {});
  for (let i = 0; i < 60 && v.currentTime < 2; i++) await new Promise(r => setTimeout(r, 500));
  const result = {playing: v.currentTime >= 2, time: v.currentTime,
                  error: error || (v.error && (v.error.message || 'code ' + v.error.code)) || null};
  v.pause();
  return result;
}
(async () => {
  const report = {
    userAgent: navigator.userAgent, MSE: 'MediaSource' in window,
    MMS: 'ManagedMediaSource' in window, WebRTC: 'RTCPeerConnection' in window,
    nativeHLS: native, hlsjsLoaded: !!window.Hls
  };
  report.withHlsJs = window.Hls && Hls.isSupported() ? await play((v, fail) => {
    const hls = new Hls();
    hls.on(Hls.Events.ERROR, (_, d) => { if (d.fatal) fail(d.details); });
    hls.loadSource(URL_); hls.attachMedia(v);
  }) : 'not supported';
  report.withNativeHls = native ? await play(v => { v.src = URL_; }) : 'not supported';
  document.getElementById('out').textContent = JSON.stringify(report, null, 1);
  await fetch('/report', {method: 'POST', body: JSON.stringify(report)});
})();
</script>""".replace("%STREAM%", STREAM)


def publish(title, report):
    """Show a report in the log, the run summary and as an annotation."""
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(title, text, flush=True)
    with open(f"results/{title}.json", "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"## {title}\n\n```json\n{text}\n```\n")
    line = json.dumps(report, ensure_ascii=False).replace("%", "%25")
    print(f"::notice title={title}::{line}", flush=True)


def open_in_simulator(url):
    subprocess.run(["xcrun", "simctl", "openurl", os.environ["UDID"], url],
                   timeout=120, check=True)


def self_test():
    """Return the report posted by the self-test page, or None."""
    reports, done = [], threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = SELF_TEST.encode() if self.path == "/" else b""
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            reports.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()
            done.set()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for _ in range(3):
            try:
                open_in_simulator("http://localhost:8765/")
            except subprocess.SubprocessError as e:
                print("Could not open Safari:", e, flush=True)
            if done.wait(100):
                break
    finally:
        server.shutdown()
    return reports[0] if reports else None


def new_session():
    """Safari can be slow to start on CI, so try more than once."""
    for attempt in range(1, 4):
        try:
            return call("POST", "/session", {"capabilities": {"alwaysMatch": {
                "browserName": "safari", "platformName": "iOS",
                "safari:useSimulator": True,
                "safari:deviceUDID": os.environ["UDID"]}}})
        except (RuntimeError, OSError) as e:
            print(f"Session attempt {attempt} failed: {str(e)[:300]}", flush=True)
            time.sleep(5)
    return None


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(DRIVER + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            return json.load(res)["value"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(e.read().decode(errors="replace")) from None


def check_page(url, selector):
    session = new_session()
    if session is None:
        publish("Page", {"error": "could not connect to Safari, page was not tested"})
        return
    base = "/session/" + session["sessionId"]

    def js(script):
        return call("POST", base + "/execute/sync", {"script": script, "args": []})

    def shot(name):
        with open(f"results/{name}.png", "wb") as f:
            f.write(base64.b64decode(call("GET", base + "/screenshot")))

    def each_frame(action):
        """Run action in the page and in each of its direct iframes."""
        out = []
        call("POST", base + "/frame", {"id": None})
        frames = call("POST", base + "/elements",
                      {"using": "css selector", "value": "iframe"})
        for frame in [None] + frames:
            try:
                call("POST", base + "/frame", {"id": None})
                if frame:
                    call("POST", base + "/frame", {"id": frame})
                out.append(action())
            except RuntimeError as e:
                print("Frame skipped:", str(e)[:200])
        call("POST", base + "/frame", {"id": None})
        return out

    def click_play():
        for el in call("POST", base + "/elements",
                       {"using": "css selector", "value": selector})[:1]:
            call("POST", f"{base}/element/{el[ELEMENT]}/click", {})
            print("Play button clicked")

    try:
        call("POST", base + "/url", {"url": url})
        time.sleep(10)
        shot("1-loaded")
        if selector:
            each_frame(click_play)
            time.sleep(3)
        each_frame(lambda: js(PLAY))
        time.sleep(15)
        first = each_frame(lambda: js(PROBE))
        time.sleep(10)
        second = each_frame(lambda: js(PROBE))
        shot("2-after-play")

        def furthest(report):
            return max((v["time"] or 0 for f in report for v in f["videos"]), default=0)

        playing = furthest(second) > furthest(first)
        publish("Page", {"playing": playing, "frames": second})
    finally:
        call("DELETE", base)


def main():
    url = os.environ["PAGE_URL"]
    if not url.startswith(("http://", "https://")):
        sys.exit("URL must start with http:// or https://")
    os.makedirs("results", exist_ok=True)

    report = self_test()
    publish("Self-test", report or {"error": "no report from the simulator"})
    check_page(url, os.environ.get("PLAY_SELECTOR"))
    if report is None:
        sys.exit(1)


if __name__ == "__main__":
    main()
