/* One live scan at a time. Frames stay in a detached canvas and never enter the form. */
(() => {
  const camera = document.querySelector("[data-vr-scan-camera]");
  if (!camera) return;
  const form = camera.closest("form");
  const field = form.elements.namedItem("identifier");
  const button = camera.querySelector("button");
  const status = camera.querySelector('[role="status"]');
  const preview = camera.querySelector("#scan-preview");
  const video = preview.querySelector("video");
  const fallback = "Type the identifier or use a scanner.";
  let decoder;
  let active;

  camera.hidden = false;
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia ||
      !form.requestSubmit || !("onformdata" in form)) {
    button.disabled = true;
    status.textContent = (window.isSecureContext ? "Camera scanning is unavailable. " :
      "Camera scanning requires HTTPS. ") + fallback;
    return;
  }

  function loadDecoder() {
    if (!decoder) {
      decoder = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = camera.dataset.reader;
        script.integrity = camera.dataset.integrity;
        script.onload = () => resolve(window.ZXing);
        script.onerror = () => {
          script.remove();
          decoder = null;
          reject(new Error());
        };
        document.head.append(script);
      });
    }
    return decoder;
  }

  function release(stream) {
    for (const track of stream.getTracks()) track.stop();
  }

  function stop(message = "Camera stopped.", focus = false) {
    if (!active) return;
    const scan = active;
    active = null;
    clearTimeout(scan.timer);
    if (scan.stream) release(scan.stream);
    video.pause();
    video.srcObject = null;
    preview.hidden = true;
    button.setAttribute("aria-expanded", "false");
    button.textContent = "Use camera";
    status.textContent = message;
    if (focus) field.focus();
  }

  function fail(scan, message) {
    if (active === scan) stop(message + " " + fallback, true);
  }

  function submit(text) {
    stop("Submitting scan…");
    // A text input would remove line breaks, possibly changing an invalid code to a valid one.
    // Replace only this submission's value, without displaying it or keeping it on the page.
    const supply = event => event.formData.set(field.name, text);
    form.addEventListener("formdata", supply);
    try {
      form.requestSubmit();
    } finally {
      form.removeEventListener("formdata", supply);
    }
  }

  function read(scan, zxing) {
    const canvas = document.createElement("canvas");
    const context = canvas.getContext("2d", { willReadFrequently: true });
    const readers = [new zxing.QRCodeReader(), new zxing.Code128Reader()];
    let sideways = false;
    let attempts = 0;

    function frame() {
      if (active !== scan) return;
      if (document.hidden || !form.isConnected || form.dataset.vrSubmitting) {
        stop();
        return;
      }
      try {
        if (video.readyState >= video.HAVE_CURRENT_DATA) {
          const scale = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight));
          const width = Math.round(video.videoWidth * scale);
          const height = Math.round(video.videoHeight * scale);
          // Alternate orientations so a linear label can run across or down the preview.
          canvas.width = sideways ? height : width;
          canvas.height = sideways ? width : height;
          if (sideways) context.setTransform(0, 1, -1, 0, height, 0);
          sideways = !sideways;
          context.drawImage(video, 0, 0, width, height);
          const source = new zxing.HTMLCanvasElementLuminanceSource(canvas);
          const bitmap = new zxing.BinaryBitmap(new zxing.HybridBinarizer(source));
          for (const reader of readers) {
            try {
              const result = reader.decode(bitmap);
              submit(result.getText());
              return;
            } catch (error) {
              if (!(error instanceof zxing.NotFoundException ||
                    error instanceof zxing.FormatException ||
                    error instanceof zxing.ChecksumException)) throw error;
            }
          }
        }
      } catch {
        fail(scan, "The camera could not read the label.");
        return;
      } finally {
        canvas.width = 0;
      }
      if (++attempts === 20) {
        status.textContent = "No code read yet. Move closer or stop the camera. " + fallback;
      }
      scan.timer = setTimeout(frame, 200);
    }
    frame();
  }

  async function start() {
    if (document.hidden || form.dataset.vrSubmitting) return;
    const scan = {};
    active = scan;
    button.textContent = "Stop camera";
    button.focus();
    status.textContent = "Loading the barcode reader…";
    try {
      const zxing = await loadDecoder();
      if (active !== scan) return;
      status.textContent = "Waiting for camera access…";
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } },
      });
      // A pending browser permission request can outlive Stop or even another camera session.
      if (active !== scan) {
        release(stream);
        return;
      }
      scan.stream = stream;
      const track = stream.getVideoTracks()[0];
      if (!track || track.readyState === "ended") throw new Error();
      track.addEventListener("ended", () => fail(scan, "The camera disconnected."));
      preview.hidden = false;
      button.setAttribute("aria-expanded", "true");
      video.srcObject = stream;
      await video.play();
      if (active !== scan) return;
      status.textContent = "Center one complete QR code or Code 128 barcode.";
      camera.scrollIntoView({ block: "nearest" });
      read(scan, zxing);
    } catch (error) {
      if (error.name === "NotAllowedError") fail(scan, "Camera access was denied.");
      else if (error.name === "NotFoundError") fail(scan, "No camera was found.");
      else fail(scan, "Camera scanning is unavailable.");
    }
  }

  button.addEventListener("click", () => {
    if (active) stop("Camera stopped.", true);
    else start();
  });
  button.addEventListener("keydown", event => {
    if (event.key === "Escape") stop("Camera stopped.", true);
  });
  document.addEventListener("focusin", event => {
    if (!camera.contains(event.target)) stop();
  });
  field.addEventListener("input", () => stop());
  document.addEventListener("submit", () => stop());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stop();
  });
  window.addEventListener("pagehide", () => stop());
})();
