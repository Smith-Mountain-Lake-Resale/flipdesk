// Camera QR scanning with jsQR (vendor/jsQR.js, Apache-2.0). Location labels
// encode ".../l/L0007" (often upper-cased for a compact QR) or a bare code.
const SCAN_URL_RE = /\/l\/([A-Za-z0-9_-]{1,20})(?:[/?#]|$)/i;
const CODE_RE = /^[A-Za-z]{0,3}\d{1,8}$|^L[A-Za-z0-9_-]{1,19}$/;

export function parseLocationScan(text) {
  const t = String(text || "").trim();
  const m = t.match(SCAN_URL_RE);
  if (m) return m[1].toUpperCase();
  if (CODE_RE.test(t)) return t.toUpperCase();
  return null;
}

/** Start the camera on `video`; calls onResult(text) once per new code. Returns stop(). */
export async function startScanner(video, onResult, onMessage = () => {}) {
  let stream = null, raf = 0, stopped = false, last = "";
  const stop = () => {
    stopped = true;
    cancelAnimationFrame(raf);
    if (stream) stream.getTracks().forEach((t) => t.stop());
    video.srcObject = null;
  };
  if (!navigator.mediaDevices?.getUserMedia) { onMessage("This device can't use the camera here — type the code instead."); return stop; }
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } }, audio: false });
  } catch (e) {
    onMessage(e.name === "NotAllowedError" ? "Camera permission was denied. Allow it in system settings, or type the code." : "No camera available — type the code instead.");
    return stop;
  }
  if (stopped) { stop(); return stop; }
  video.srcObject = stream;
  await video.play().catch(() => {});
  const canvas = document.createElement("canvas");
  const g = canvas.getContext("2d", { willReadFrequently: true });
  const BarcodeDetectorCtor = window.BarcodeDetector;
  const detector = BarcodeDetectorCtor ? new BarcodeDetectorCtor({ formats: ["qr_code", "code_128", "code_39", "ean_13", "upc_a"] }) : null;
  const tick = async () => {
    if (stopped) return;
    if (video.readyState >= 2 && video.videoWidth) {
      let text = null;
      try {
        if (detector) {
          const codes = await detector.detect(video);
          if (codes.length) text = codes[0].rawValue;
        } else if (window.jsQR) {
          const w = 640, h = Math.round((video.videoHeight / video.videoWidth) * 640);
          canvas.width = w; canvas.height = h;
          g.drawImage(video, 0, 0, w, h);
          const r = window.jsQR(g.getImageData(0, 0, w, h).data, w, h, { inversionAttempts: "dontInvert" });
          if (r) text = r.data;
        }
      } catch { /* keep trying */ }
      if (text && text !== last) {
        last = text;
        if (navigator.vibrate) navigator.vibrate(40);
        onResult(text);
      }
    }
    raf = requestAnimationFrame(tick);
  };
  raf = requestAnimationFrame(tick);
  return stop;
}
