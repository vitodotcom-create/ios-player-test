"""Open a page in iPhone simulator Safari and report how its player behaves."""
import base64
import json
import os
import sys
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


def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(DRIVER + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            return json.load(res)["value"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(e.read().decode(errors="replace")) from None


def main():
    url = os.environ["PAGE_URL"]
    if not url.startswith(("http://", "https://")):
        sys.exit("URL must start with http:// or https://")
    selector = os.environ.get("PLAY_SELECTOR")

    session = call("POST", "/session", {"capabilities": {"alwaysMatch": {
        "browserName": "safari", "platformName": "iOS",
        "safari:useSimulator": True, "safari:deviceType": "iPhone"}}})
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
        report = {"playing": playing, "frames": second}
        text = json.dumps(report, indent=2, ensure_ascii=False)
        print(text)
        with open("results/report.json", "w", encoding="utf-8") as f:
            f.write(text)
        with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a") as f:
            f.write(f"## Video playing: {'YES' if playing else 'NO'}\n\n```json\n{text}\n```\n")
    finally:
        call("DELETE", base)


if __name__ == "__main__":
    main()
