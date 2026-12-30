// S8 photo upload preparation in JS: streams multipart/form-data (no whole-body copies or
// Blob), validates each photo like the Blood validator, converts through the Images binding
// with the production API shape, and hands the app a small JSON body of WebP copies.
const MAX_UPLOAD = 20 * 1024 * 1024;
const MAX_EDGE = 1920;
const MAX_PIXELS = 64_000_000;
const HEAD_CAP = 2 * 1024 * 1024;
const enc = new TextEncoder();
const dec = new TextDecoder();

function tooLarge() {
  return new Response("Request body too large.\n", {
    status: 413,
    headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
  });
}

function cleanHeaders(headers) {
  const h = new Headers(headers);
  for (const name of [...h.keys()]) if (name.toLowerCase().startsWith("x-vhub-")) h.delete(name);
  return h;
}

function uploadName(raw) {
  let s = String(raw ?? "");
  const slash = Math.max(s.lastIndexOf("/"), s.lastIndexOf("\\"));
  if (slash >= 0) s = s.slice(slash + 1);
  return s.slice(0, 100);
}

function concat(a, b) {
  if (!a.length) return b;
  if (!b.length) return a;
  const out = new Uint8Array(a.length + b.length);
  out.set(a, 0);
  out.set(b, a.length);
  return out;
}

function startsWith(d, s) {
  if (d.length < s.length) return false;
  for (let i = 0; i < s.length; i++) if (d[i] !== s[i]) return false;
  return true;
}

function u16be(d, i) { return d[i] * 256 + d[i + 1]; }
function u32be(d, i) { return ((d[i] * 16777216) + (d[i + 1] << 16) + (d[i + 2] << 8) + d[i + 3]) >>> 0; }
function u16le(d, i) { return d[i] + d[i + 1] * 256; }
function u32le(d, i) { return (d[i] + d[i + 1] * 256 + d[i + 2] * 65536 + d[i + 3] * 16777216) >>> 0; }
function u24le(d, i) { return d[i] + d[i + 1] * 256 + d[i + 2] * 65536; }
function ascii(d, a, b) { return String.fromCharCode(...d.subarray(a, b)); }

function heifBrand(d, i) {
  if (i + 4 > d.length) return false;
  const b = ascii(d, i, i + 4);
  return b === "heic" || b === "heix" || b === "hevc" || b === "hevx" || b === "heim" || b === "heis" || b === "mif1" || b === "msf1";
}

function sniff(data) {
  if (data.length >= 3 && data[0] === 255 && data[1] === 216 && data[2] === 255) return "JPEG";
  if (data.length >= 8 && data[0] === 137 && startsWith(data.subarray(1, 8), enc.encode("PNG\r\n\x1a\n"))) return "PNG";
  if (data.length >= 12 && startsWith(data, enc.encode("RIFF")) && startsWith(data.subarray(8), enc.encode("WEBP"))) return "WEBP";
  if (data.length >= 12 && startsWith(data.subarray(4), enc.encode("ftyp"))) {
    if (heifBrand(data, 8)) return "HEIF";
    const box = u32be(data, 0);
    const end = Math.min(data.length, box >= 16 ? box : 64);
    for (let i = 16; i + 4 <= end; i += 4) if (heifBrand(data, i)) return "HEIF";
    return "AVIF";
  }
  if (data.length >= 6 && (startsWith(data, enc.encode("GIF87a")) || startsWith(data, enc.encode("GIF89a")))) return "GIF";
  if (data.length >= 4 && ((data[0] === 73 && data[1] === 73 && data[2] === 42 && data[3] === 0) || (data[0] === 77 && data[1] === 77 && data[2] === 0 && data[3] === 42))) return "TIFF";
  if (data.length >= 2 && data[0] === 66 && data[1] === 77) return "BMP";
  return "";
}

function jpegDims(d, final) {
  let i = 2;
  while (i + 3 < d.length) {
    if (d[i] !== 255) { i++; continue; }
    let skip = 0;
    while (i + skip < d.length && d[i + skip] === 255) skip++;
    if (i + skip >= d.length) return final ? null : undefined;
    const m = d[i + skip];
    const pos = i + skip + 1;
    if (m === 216 || m === 1 || (m >= 208 && m <= 215)) { i = pos; continue; }
    if (m === 217 || m === 218) return null;
    if (pos + 2 > d.length) return final ? null : undefined;
    const len = u16be(d, pos);
    if (len < 2) return null;
    if (pos + len > d.length) return final ? null : undefined;
    if (m === 192 || m === 193 || m === 194 || m === 195 || m === 197 || m === 198 || m === 199 || m === 201 || m === 202 || m === 203 || m === 205 || m === 206 || m === 207) {
      if (len < 7) return null;
      const h = u16be(d, pos + 3), w = u16be(d, pos + 5);
      return w > 0 && h > 0 ? [w, h] : null;
    }
    i = pos + len;
  }
  return final ? null : undefined;
}

function webpDims(d, final) {
  if (d.length < 12) return final ? null : undefined;
  let pos = 12, found = null;
  while (pos + 8 <= d.length) {
    const tag = ascii(d, pos, pos + 4);
    const size = u32le(d, pos + 4);
    const start = pos + 8;
    if (tag === "VP8X") {
      if (size < 10 || start + 10 > d.length) return final ? null : undefined;
      const w = 1 + u24le(d, start + 4), h = 1 + u24le(d, start + 7);
      return w > 0 && h > 0 ? [w, h] : null;
    }
    if (tag === "VP8 " && size >= 10) {
      if (start + 10 > d.length) return final ? null : undefined;
      const w = u16le(d, start + 6) & 0x3FFF, h = u16le(d, start + 8) & 0x3FFF;
      if (w > 0 && h > 0) found = [w, h];
      return found;
    }
    if (tag === "VP8L" && size >= 5) {
      if (start + 5 > d.length) return final ? null : undefined;
      const bits = u32le(d, start + 1);
      const w = 1 + (bits & 0x3FFF), h = 1 + ((bits >>> 14) & 0x3FFF);
      if (w > 0 && h > 0) found = [w, h];
      return found;
    }
    pos = start + size + (size % 2);
    if (pos > d.length) return final ? null : undefined;
  }
  return final ? null : undefined;
}

function heifDims(d, final) {
  let from = 0, best = null, bestArea = 0;
  while (from + 16 <= d.length) {
    const idx = dec.decode(d.subarray(from)).indexOf("ispe");
    if (idx < 0) break;
    const at = from + idx;
    if (at + 16 <= d.length) {
      const w = u32be(d, at + 8), h = u32be(d, at + 12);
      if (w > 0 && h > 0 && w * h > bestArea) { best = [w, h]; bestArea = w * h; }
    }
    from = at + 4;
  }
  if (best) return best;
  return final ? null : undefined;
}

function validateHead(d, final) {
  if (d.length < 12 && !final) return { kind: "need" };
  if (d.length < 2) return { kind: "error", message: "That file isn't a photo vHub can read." };
  const format = sniff(d);
  if (!format) return { kind: "error", message: "That file isn't a photo vHub can read." };
  if (!(format === "JPEG" || format === "PNG" || format === "WEBP" || format === "HEIF")) {
    return { kind: "error", message: `${format} isn't a photo format vHub takes.` };
  }
  let dims;
  if (format === "JPEG") dims = jpegDims(d, final);
  else if (format === "PNG") {
    if (d.length < 24) dims = final ? null : undefined;
    else dims = (ascii(d, 12, 16) === "IHDR") ? [u32be(d, 16), u32be(d, 20)] : null;
  } else if (format === "WEBP") dims = webpDims(d, final);
  else dims = heifDims(d, final);
  if (dims === undefined) return { kind: "need" };
  if (!dims) return { kind: "error", message: "That file isn't a photo vHub can read." };
  const [w, h] = dims;
  if (!(w > 0 && h > 0) || w * h > MAX_PIXELS) return { kind: "error", message: "That file isn't a photo vHub can read." };
  return { kind: "ok", width: w, height: h };
}

async function convertStream(env, stream) {
  try {
    let img = env.IMAGES.input(stream);
    img = img.transform({ width: MAX_EDGE, height: MAX_EDGE, fit: "scale-down" });
    const out = await img.output({ format: "image/webp", quality: 82, anim: false });
    const res = await out.response();
    const buf = await res.arrayBuffer();
    if (!res.ok) {
      const detail = dec.decode(new Uint8Array(buf)).slice(0, 200).replace(/\s+/g, " ");
      return { ok: false, log: `images conversion answered ${res.status}: ${detail}` };
    }
    return { ok: true, bytes: new Uint8Array(buf) };
  } catch (e) {
    const reason = String(e?.message ?? e).replace(/\s+/g, " ").slice(0, 200);
    return { ok: false, log: `images conversion failed: ${reason}` };
  }
}

function base64(bytes) {
  let out = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    out += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  return btoa(out);
}

function indexOfBytes(hay, needle, from = 0) {
  if (!needle.length || hay.length < needle.length) return -1;
  const first = needle[0];
  const last = hay.length - needle.length;
  outer: for (let i = from; i <= last; i++) {
    if (hay[i] !== first) continue;
    for (let j = 1; j < needle.length; j++) if (hay[i + j] !== needle[j]) continue outer;
    return i;
  }
  return -1;
}

async function parseMultipart(request, boundary, env, maxBody, auth) {
  const reader = request.body.getReader();
  const delim = enc.encode("\r\n--" + boundary);
  const first = enc.encode("--" + boundary);
  const sep = enc.encode("\r\n\r\n");
  let buf = new Uint8Array(0);
  let state = "start";
  let total = 0;
  let tooBig = false;
  let headersText = "";
  let fieldName = "";
  let fieldFilename = null;
  let fieldData = new Uint8Array(0);
  let fieldTooBig = false;
  let tooMany = false;
  let fileParts = 0;
  const files = [];
  let current = null;
  const endFieldPart = async () => {
    if (fieldFilename === null && fieldName === "csrfmiddlewaretoken" && !auth.checked) {
      const tok = fieldTooBig ? "" : dec.decode(fieldData);
      if (!(await auth.ensure(tok))) return false;
    }
    return true;
  };

  const writeSafe = async (st, chunk) => {
    if (!st.writer || !chunk.length) return;
    try { await st.writer.write(chunk); }
    catch (e) { st.writer = null; st.writeError = String(e?.message ?? e).slice(0, 200); }
  };
  const startConvert = (st) => {
    st.status = "convert";
    const ts = new TransformStream();
    st.writer = ts.writable.getWriter();
    st.imagePromise = convertStream(env, ts.readable);
  };
  const fileData = async (st, chunk) => {
    st.count += chunk.length;
    if (st.count > MAX_UPLOAD) {
      st.tooBig = true;
      if (st.writer) { const w = st.writer; st.writer = null; try { await w.abort(new Error("too big")); } catch {} }
      return;
    }
    if (st.tooBig) return;
    if (st.status === "head") {
      if (st.head.length < HEAD_CAP) {
        const room = HEAD_CAP - st.head.length;
        st.head = concat(st.head, chunk.length > room ? chunk.subarray(0, room) : chunk);
      }
      const v = validateHead(st.head, false);
      if (v.kind === "error") { st.status = "error"; st.problem = v.message; st.head = new Uint8Array(0); return; }
      if (v.kind === "ok") {
        startConvert(st);
        const h = st.head; st.head = new Uint8Array(0);
        await writeSafe(st, h);
        return;
      }
      if (st.head.length >= HEAD_CAP) { st.status = "error"; st.problem = "That file isn't a photo vHub can read."; st.head = new Uint8Array(0); }
      return;
    }
    if (st.status === "convert") await writeSafe(st, chunk);
  };
  const startPart = async (headers) => {
    const lower = headers.toLowerCase();
    const disp = headers.split(/\r?\n/).find((l) => lower.includes("content-disposition") && l.toLowerCase().startsWith("content-disposition")) || "";
    const nm = /(?:^|;\s*)name="([^"]*)"/i.exec(disp);
    const fn = /(?:^|;\s*)filename="([^"]*)"/i.exec(disp);
    fieldName = nm ? nm[1] : "";
    fieldFilename = fn ? fn[1] : null;
    fieldData = new Uint8Array(0);
    fieldTooBig = false;
    if (fieldFilename !== null) {
      fileParts += 1;
      if (fileParts > 40) { tooMany = true; current = null; return; }
    }
    if (fieldFilename !== null && fieldName === "photos") {
      if (!auth.checked && !(await auth.ensure(""))) { current = null; return; }
      const name = uploadName(fieldFilename);
      current = { name, status: "head", head: new Uint8Array(0), count: 0, tooBig: false, problem: "", log: "", writer: null, imagePromise: null, writeError: "" };
      files.push(current);
    } else {
      current = null;
    }
  };
  const fieldBytes = (chunk) => {
    if (current) return;
    if (fieldTooBig) return;
    if (fieldData.length + chunk.length > 65536) { fieldTooBig = true; fieldData = new Uint8Array(0); return; }
    fieldData = concat(fieldData, chunk);
  };
  const endPart = async () => {
    if (!current) { await endFieldPart(); return; }
    const st = current;
    if (st.status === "head") {
      const v = validateHead(st.head, true);
      if (v.kind === "error") { st.status = "error"; st.problem = v.message; }
      else if (v.kind === "ok") { startConvert(st); }
      else { st.status = "error"; st.problem = "That file isn't a photo vHub can read."; }
    }
    if (st.status === "convert") {
      if (st.writer) { const w = st.writer; st.writer = null; try { await w.close(); } catch {} }
      const result = await st.imagePromise;
      if (result.ok) { st.ok = true; st.b64 = base64(result.bytes); }
      else { st.ok = false; st.problem = `${st.name} didn't save. Try again.`; st.log = result.log; }
    } else {
      if (st.problem.length) st.problem = `${st.name}: ${st.problem}`;
    }
    if (st.tooBig) { st.ok = false; st.b64 = ""; st.problem = `${st.name} is over 20 MB.`; st.log = ""; }
    current = null;
  };

  const process = async (eof) => {
    while (true) {
      if (state === "start") {
        const idx = indexOfBytes(buf, first);
        if (idx < 0) { if (eof) return; const keep = Math.min(buf.length, first.length - 1); buf = buf.subarray(buf.length - keep); return; }
        buf = buf.subarray(idx + first.length);
        state = "after";
        continue;
      }
      if (state === "after") {
        if (buf.length < 2) { if (eof) return; return; }
        if (buf[0] === 45 && buf[1] === 45) { state = "end"; return; }
        if (buf[0] === 13 && buf[1] === 10) { buf = buf.subarray(2); state = "headers"; continue; }
        return;
      }
      if (state === "headers") {
        const idx = indexOfBytes(buf, sep);
        if (idx < 0) { if (buf.length > 65536 || eof) return; return; }
        headersText = dec.decode(buf.subarray(0, idx));
        buf = buf.subarray(idx + 4);
        await startPart(headersText);
        if (auth.failed) return;
        state = "data";
        continue;
      }
      if (state === "data") {
        const idx = indexOfBytes(buf, delim);
        if (idx >= 0) {
          const chunk = buf.subarray(0, idx);
          if (current) await fileData(current, chunk); else fieldBytes(chunk);
          await endPart();
          if (auth.failed) return;
          buf = buf.subarray(idx + delim.length);
          state = "after";
          continue;
        }
        let keep = delim.length - 1;
        if (buf.length > keep) {
          const emit = buf.subarray(0, buf.length - keep);
          if (current) await fileData(current, emit); else fieldBytes(emit);
          buf = buf.subarray(buf.length - keep);
        }
        if (eof) { if (current) { await fileData(current, buf); await endPart(); } }
        return;
      }
      return;
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value) {
        total += value.length;
        if (total > maxBody) { tooBig = true; try { await reader.cancel(); } catch {} break; }
        buf = concat(buf, value);
      }
      await process(false);
      if (auth.failed) { try { await reader.cancel(); } catch {} break; }
      if (tooMany) { try { await reader.cancel(); } catch {} break; }
    }
    if (!auth.failed && !tooBig) await process(true);
  } finally {
    try { reader.releaseLock(); } catch {}
  }
  if (auth.failed) return { auth: auth.response, tooLarge: false, tooMany: false, files: [] };
  if (tooBig) return { tooLarge: true, tooMany: false, files: [] };
  if (tooMany) return { tooLarge: false, tooMany: true, files: [] };
  return {
    tooLarge: false,
    tooMany: false,
    auth: null,
    files: files.map((f) => f.ok
      ? { name: f.name, ok: true, data: f.b64 }
      : { name: f.name, ok: false, problem: f.problem, log: f.log || "" }),
  };
}

async function photoPreflight(request, env, ctx, app, now, token) {
  const pre = new Headers(cleanHeaders(request.headers));
  pre.delete("content-type");
  pre.delete("content-length");
  pre.set("x-vhub-now", now);
  pre.set("x-vhub-photo-preflight", "1");
  if (token === null) pre.delete("x-csrftoken");
  else pre.set("x-csrftoken", token);
  return app.fetch(new Request(request.url, { method: "POST", headers: pre }), env, ctx);
}

export async function handlePhotoMultipart(request, env, ctx, app, maxBody) {
  const len = Number(request.headers.get("content-length") ?? 0);
  if (len > maxBody) return tooLarge();
  const ct = request.headers.get("content-type") || "";
  const bm = /boundary=(?:"([^"]+)"|([^;]+))/i.exec(ct);
  if (!bm) return null;
  const boundary = (bm[1] || bm[2] || "").trim();
  if (!boundary) return null;
  const now = String(Math.floor(Date.now() / 1000));
  const clean = cleanHeaders(request.headers);
  const headerToken = request.headers.has("x-csrftoken") ? (request.headers.get("x-csrftoken") ?? "") : null;
  const auth = {
    token: headerToken,
    checked: false,
    failed: false,
    response: null,
    async ensure(tok) {
      if (this.checked) return true;
      const res = await photoPreflight(request, env, ctx, app, now, tok);
      if (res.status !== 204) { this.failed = true; this.response = res; return false; }
      this.token = tok;
      this.checked = true;
      return true;
    },
  };
  if (auth.token !== null && !(await auth.ensure(auth.token))) return auth.response;
  let parsed;
  try {
    parsed = await parseMultipart(request, boundary, env, maxBody, auth);
  } catch (e) {
    console.error("vhub photo prep failed:", e?.stack ?? e);
    const h = cleanHeaders(request.headers);
    h.delete("content-type");
    h.delete("content-length");
    h.set("x-vhub-now", now);
    if (auth.token !== null) h.set("x-csrftoken", auth.token);
    else h.delete("x-csrftoken");
    return app.fetch(new Request(request.url, { method: "POST", headers: h, body: "" }), env, ctx);
  }
  if (parsed.auth) return parsed.auth;
  if (parsed.tooLarge) return tooLarge();
  if (parsed.tooMany) return new Response("Too many files.\n", { status: 400, headers: { "content-type": "text/plain; charset=utf-8" } });
  const forward = new Headers(clean);
  forward.delete("content-length");
  forward.delete("content-type");
  forward.set("content-type", "application/json");
  forward.set("x-vhub-now", now);
  forward.set("x-vhub-photo-preconverted", "1");
  forward.set("x-csrftoken", auth.token ?? "");
  return app.fetch(new Request(request.url, { method: "POST", headers: forward, body: JSON.stringify({ files: parsed.files }) }), env, ctx);
}
