(function (g) {
  const MAX_EDGE = 720;
  const FPS_MS = 80;
  const NO_HIT_MS = 5000;
  const COOLDOWN_MS = 1500;
  const WORKER_URL = "/static/core/mobile/scanner/worker.js";
  let worker = null;
  let inflight = null;
  let detector = null;

  function ensureWorker() {
    if (worker) return worker;
    worker = new Worker(WORKER_URL);
    worker.onmessage = function (ev) {
      const fn = inflight;
      inflight = null;
      if (fn) fn(ev.data || { text: "", engine: "" });
    };
    worker.onerror = function () {
      const fn = inflight;
      inflight = null;
      if (fn) fn({ text: "", engine: "" });
    };
    return worker;
  }

  function frameImageData(video) {
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) return null;
    const long = Math.max(vw, vh);
    const scale = long > MAX_EDGE ? MAX_EDGE / long : 1;
    const w = Math.max(1, Math.round(vw * scale));
    const h = Math.max(1, Math.round(vh * scale));
    const canvas = frameImageData._c || (frameImageData._c = document.createElement("canvas"));
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(video, 0, 0, w, h);
    return ctx.getImageData(0, 0, w, h);
  }

  function decodeWorker(img) {
    return new Promise(function (resolve) {
      const w = ensureWorker();
      if (inflight) {
        resolve({ text: "", engine: "" });
        return;
      }
      inflight = resolve;
      w.postMessage({ w: img.width, h: img.height, buf: img.data.buffer }, [img.data.buffer]);
    });
  }

  async function decodeDetector(video) {
    if (!("BarcodeDetector" in g)) return "";
    try {
      if (!detector) detector = new BarcodeDetector({ formats: ["qr_code"] });
      const codes = await detector.detect(video);
      return (codes[0] && codes[0].rawValue) || "";
    } catch (e) {
      return "";
    }
  }

  async function decodeVideo(video) {
    const img = frameImageData(video);
    let result = { text: "", engine: "", lowLight: false };
    if (img) {
      try {
        const r = await decodeWorker(img);
        if (r) result = r;
        if (result.text) return result;
      } catch (e) {}
    }
    const text = await decodeDetector(video);
    if (text) return { text: text, engine: "barcodeDetector", lowLight: !!result.lowLight };
    return result;
  }

  function videoTrack(video) {
    const stream = video && video.srcObject;
    if (!stream || !stream.getVideoTracks) return null;
    return stream.getVideoTracks()[0] || null;
  }

  function canTorch(video) {
    const t = videoTrack(video);
    try {
      const caps = t && t.getCapabilities && t.getCapabilities();
      return !!(caps && caps.torch);
    } catch (e) {
      return false;
    }
  }

  async function setTorch(video, on) {
    const t = videoTrack(video);
    if (!t || !canTorch(video)) return false;
    try {
      await t.applyConstraints({ advanced: [{ torch: !!on }] });
      return true;
    } catch (e) {
      return false;
    }
  }

  function createLoop(video, opts) {
    opts = opts || {};
    let timer = 0;
    let stopped = false;
    let lastHit = 0;
    let armed = 0;
    let missSent = false;

    function later() {
      if (!stopped) timer = setTimeout(tick, FPS_MS);
    }

    async function tick() {
      if (stopped) return;
      const now = Date.now();
      if (!armed) armed = now;
      if (now - lastHit < COOLDOWN_MS) {
        later();
        return;
      }
      try {
        const r = await decodeVideo(video);
        if (stopped) return;
        if (r && r.text) {
          lastHit = Date.now();
          missSent = false;
          armed = Date.now();
          if (opts.onHit) opts.onHit(r);
        } else if (!missSent && now - armed >= NO_HIT_MS) {
          missSent = true;
          if (opts.onMiss) opts.onMiss();
        } else if (!missSent && r && r.lowLight && opts.onHint) {
          opts.onHint("low-light");
        }
      } catch (e) {}
      later();
    }

    later();
    return {
      stop: function () {
        stopped = true;
        clearTimeout(timer);
      },
    };
  }

  g.KnoveraScanner = {
    decodeVideo: decodeVideo,
    createLoop: createLoop,
    canTorch: canTorch,
    setTorch: setTorch,
    FPS_MS: FPS_MS,
    NO_HIT_MS: NO_HIT_MS,
    COOLDOWN_MS: COOLDOWN_MS,
  };
})(typeof window !== "undefined" ? window : self);
