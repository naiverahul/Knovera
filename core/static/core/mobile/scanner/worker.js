importScripts("/static/core/mobile/scanner/zxing-wasm-reader.js");
importScripts("/static/core/mobile/jsQR.js");

const WASM = "/static/core/mobile/scanner/zxing_reader.wasm";
let zxingReady = null;

function bootZxing() {
  if (zxingReady) return zxingReady;
  zxingReady = ZXingWASM.getZXingModule({
    locateFile(path) {
      return path.indexOf(".wasm") >= 0 ? WASM : path;
    },
  });
  return zxingReady;
}

function asImageData(buf, w, h) {
  return new ImageData(new Uint8ClampedArray(buf), w, h);
}

self.onmessage = async (ev) => {
  const msg = ev.data || {};
  const w = msg.w;
  const h = msg.h;
  const buf = msg.buf;
  if (!w || !h || !buf) {
    self.postMessage({ text: "", engine: "" });
    return;
  }
  try {
    await bootZxing();
    const img = asImageData(buf, w, h);
    const hits = await ZXingWASM.readBarcodesFromImageData(img, {
      formats: ["QRCode"],
      maxNumberOfSymbols: 1,
    });
    const text = (hits && hits[0] && hits[0].text) || "";
    if (text) {
      self.postMessage({ text: text, engine: "zxing" });
      return;
    }
  } catch (e) {}
  try {
    if (typeof jsQR === "function") {
      const pixels = new Uint8ClampedArray(buf);
      const code = jsQR(pixels, w, h);
      if (code && code.data) {
        self.postMessage({ text: code.data, engine: "jsqr" });
        return;
      }
    }
  } catch (e) {}
  self.postMessage({ text: "", engine: "" });
};
