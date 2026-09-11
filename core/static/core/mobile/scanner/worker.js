importScripts("/static/core/mobile/scanner/zxing-wasm-reader.js");
importScripts("/static/core/mobile/jsQR.js");

const WASM = "/static/core/mobile/scanner/zxing_reader.wasm";
const LOW_LUMA = 50;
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

function lumaAt(src, i) {
  return (src[i] * 77 + src[i + 1] * 150 + src[i + 2] * 29) >> 8;
}

function lumaMean(src) {
  let s = 0;
  const n = src.length >> 2;
  for (let i = 0; i < src.length; i += 4) s += lumaAt(src, i);
  return n ? s / n : 0;
}

function grayContrast(src, w, h) {
  const out = new Uint8ClampedArray(src.length);
  let lo = 255;
  let hi = 0;
  const y = new Uint8Array(w * h);
  for (let i = 0, p = 0; i < src.length; i += 4, p++) {
    const v = lumaAt(src, i);
    y[p] = v;
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  const span = Math.max(1, hi - lo);
  for (let p = 0, i = 0; p < y.length; p++, i += 4) {
    const v = ((y[p] - lo) * 255) / span;
    out[i] = out[i + 1] = out[i + 2] = v;
    out[i + 3] = 255;
  }
  return out;
}

function sharpen(src, w, h) {
  const out = new Uint8ClampedArray(src.length);
  out.set(src);
  const row = w * 4;
  for (let y = 1; y < h - 1; y++) {
    for (let x = 1; x < w - 1; x++) {
      const i = y * row + x * 4;
      const v = 5 * src[i] - src[i - 4] - src[i + 4] - src[i - row] - src[i + row];
      out[i] = out[i + 1] = out[i + 2] = v;
      out[i + 3] = 255;
    }
  }
  return out;
}

function adaptiveThreshold(src, w, h) {
  const half = 7;
  const integ = new Float64Array((w + 1) * (h + 1));
  const stride = w + 1;
  for (let y = 0; y < h; y++) {
    let row = 0;
    for (let x = 0; x < w; x++) {
      row += src[(y * w + x) * 4];
      integ[(y + 1) * stride + (x + 1)] = integ[y * stride + (x + 1)] + row;
    }
  }
  const out = new Uint8ClampedArray(src.length);
  for (let y = 0; y < h; y++) {
    const y0 = y - half < 0 ? 0 : y - half;
    const y1 = y + half + 1 > h ? h : y + half + 1;
    for (let x = 0; x < w; x++) {
      const x0 = x - half < 0 ? 0 : x - half;
      const x1 = x + half + 1 > w ? w : x + half + 1;
      const count = (y1 - y0) * (x1 - x0);
      const sum =
        integ[y1 * stride + x1] -
        integ[y0 * stride + x1] -
        integ[y1 * stride + x0] +
        integ[y0 * stride + x0];
      const v = src[(y * w + x) * 4] < sum / count - 8 ? 0 : 255;
      const i = (y * w + x) * 4;
      out[i] = out[i + 1] = out[i + 2] = v;
      out[i + 3] = 255;
    }
  }
  return out;
}

async function tryZxing(pixels, w, h) {
  const img = new ImageData(new Uint8ClampedArray(pixels), w, h);
  const hits = await ZXingWASM.readBarcodesFromImageData(img, {
    formats: ["QRCode"],
    maxNumberOfSymbols: 1,
  });
  return (hits && hits[0] && hits[0].text) || "";
}

function tryJsQR(pixels, w, h) {
  if (typeof jsQR !== "function") return "";
  const code = jsQR(pixels, w, h);
  return (code && code.data) || "";
}

self.onmessage = async (ev) => {
  const msg = ev.data || {};
  const w = msg.w;
  const h = msg.h;
  const buf = msg.buf;
  if (!w || !h || !buf) {
    self.postMessage({ text: "", engine: "", lowLight: false, stage: "" });
    return;
  }
  const raw = new Uint8ClampedArray(buf);
  const lowLight = lumaMean(raw) < LOW_LUMA;
  try {
    await bootZxing();
    const stages = [
      ["raw", raw],
      ["contrast", grayContrast(raw, w, h)],
    ];
    stages.push(["sharpen", sharpen(stages[1][1], w, h)]);
    stages.push(["threshold", adaptiveThreshold(stages[2][1], w, h)]);
    for (let i = 0; i < stages.length; i++) {
      const text = await tryZxing(stages[i][1], w, h);
      if (text) {
        self.postMessage({ text: text, engine: "zxing", lowLight: lowLight, stage: stages[i][0] });
        return;
      }
    }
    const last = stages[stages.length - 1][1];
    const fromJs = tryJsQR(last, w, h) || tryJsQR(raw, w, h);
    if (fromJs) {
      self.postMessage({ text: fromJs, engine: "jsqr", lowLight: lowLight, stage: "jsqr" });
      return;
    }
  } catch (e) {}
  self.postMessage({ text: "", engine: "", lowLight: lowLight, stage: "" });
};
