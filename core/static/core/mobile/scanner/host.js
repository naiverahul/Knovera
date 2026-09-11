(function (g) {
  const MAX_EDGE = 720;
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
    if (img) {
      try {
        const r = await decodeWorker(img);
        if (r && r.text) return r;
      } catch (e) {}
    }
    const text = await decodeDetector(video);
    if (text) return { text: text, engine: "barcodeDetector" };
    return { text: "", engine: "" };
  }

  g.KnoveraScanner = { decodeVideo: decodeVideo };
})(typeof window !== "undefined" ? window : self);
