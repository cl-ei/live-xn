window.apiFetch = async function (url, options) {
  options = options || {};
  const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
  let res;
  try {
    res = await fetch(url, Object.assign({ credentials: "same-origin" }, options, { headers }));
  } catch (e) {
    const err = new Error("网络请求失败，请检查网络或服务状态");
    err.code = -1;
    throw err;
  }

  const contentType = res.headers.get("content-type") || "";
  let payload = null;
  if (contentType.includes("application/json")) {
    try {
      payload = await res.json();
    } catch (e) {
      payload = null;
    }
  } else {
    try {
      payload = await res.text();
    } catch (e) {
      payload = null;
    }
  }

  // 统一响应结构：{"code": 0, "msg": "...", "data": ...}
  if (payload && typeof payload === "object" && typeof payload.code === "number") {
    if (payload.code !== 0) {
      const err = new Error(payload.msg || "请求失败");
      err.code = payload.code;
      err.data = payload.data;
      throw err;
    }
    return payload.data;
  }

  // 非统一结构的异常响应（例如 Nginx 502 或页面 HTTPException）
  if (!res.ok) {
    let msg = "请求失败 (" + res.status + ")";
    if (payload && typeof payload === "object") {
      if (typeof payload.detail === "string") msg = payload.detail;
      else if (Array.isArray(payload.detail) && payload.detail.length) msg = payload.detail[0].msg || msg;
      else if (typeof payload.msg === "string") msg = payload.msg;
    }
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return payload;
};

// 锁定/恢复底层页面滚动，避免侧边栏、抽屉或弹窗滚动时带动背景页面
window.lockBodyScroll = function (lock) {
  const body = document.body;
  if (!body) return;
  const html = document.documentElement;
  const locked = body.dataset.scrollLocked === "1";
  if (lock && !locked) {
    const y = window.scrollY || html.scrollTop || 0;
    body.dataset.scrollLocked = "1";
    body.dataset.scrollY = String(y);
    html.style.overflow = "hidden";
    body.style.position = "fixed";
    body.style.top = "-" + y + "px";
    body.style.left = "0";
    body.style.right = "0";
    body.style.width = "100%";
    body.style.overflow = "hidden";
  } else if (!lock && locked) {
    const y = parseInt(body.dataset.scrollY || "0", 10) || 0;
    body.style.position = "";
    body.style.top = "";
    body.style.left = "";
    body.style.right = "";
    body.style.width = "";
    body.style.overflow = "";
    html.style.overflow = "";
    body.dataset.scrollLocked = "0";
    window.scrollTo(0, y);
  }
};

window.copyText = async function (text) {
  if (!text) return false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) {
    // fall through to legacy copy
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch (e) {
    return false;
  }
};

window.formatTime = function (unixSeconds) {
  if (!unixSeconds) return "";
  const d = new Date(unixSeconds * 1000);
  const pad = function (n) { return String(n).padStart(2, "0"); };
  return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " +
    pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
};

window.LIVE_FILTERS = [
  { id: "none", label: "原图", css: "none" },
  { id: "warm", label: "暖色", css: "sepia(0.22) saturate(1.15) contrast(1.03)" },
  { id: "cool", label: "冷色", css: "brightness(1.03) contrast(1.05) saturate(1.05) hue-rotate(8deg)" },
  { id: "mono", label: "黑白", css: "grayscale(1) contrast(1.08)" },
  { id: "retro", label: "复古", css: "sepia(0.5) contrast(1.12) saturate(0.85)" },
  { id: "vivid", label: "鲜艳", css: "saturate(1.4) contrast(1.08)" },
  { id: "soft", label: "柔和", css: "brightness(1.05) contrast(0.94) saturate(0.9)" }
];

window.LIVE_ASPECTS = [
  { id: "16:9", label: "横屏 16:9" },
  { id: "9:16", label: "竖屏 9:16" },
  { id: "1:1", label: "方形 1:1" }
];

window.liveFilterCss = function (filterId) {
  const match = (window.LIVE_FILTERS || []).find(function (f) { return f.id === filterId; });
  return match ? match.css : "none";
};

window.liveAspectRatio = function (aspect) {
  if (aspect === "9:16") return 9 / 16;
  if (aspect === "1:1") return 1;
  return 16 / 9;
};

window.livePlayerStyle = function (aspect, fullscreen, maxVh) {
  if (fullscreen) {
    return "width:100vw;height:100vh;max-height:none;aspect-ratio:auto;background:#000;";
  }
  const ratio = window.liveAspectRatio(aspect);
  const cssRatio = aspect === "9:16" ? "9 / 16" : (aspect === "1:1" ? "1 / 1" : "16 / 9");
  const cap = maxVh || 72;
  return "aspect-ratio:" + cssRatio + ";width:min(100%, calc(" + cap + "vh * " + ratio.toFixed(4) + "));" +
    "max-height:" + cap + "vh;margin-left:auto;margin-right:auto;";
};

window.liveVideoStyle = function (filterId, crop) {
  return "filter:" + window.liveFilterCss(filterId) + ";object-fit:" + (crop ? "cover" : "contain") + ";";
};

// E2EE：32 字节随机密钥（Base64URL 编码后 43 个字符）
window.E2EE_KEY_BYTES = 32;

window.bytesToBase64Url = function (bytes) {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
};

window.base64UrlToBytes = function (str) {
  try {
    let s = String(str || "").trim().replace(/-/g, "+").replace(/_/g, "/");
    s = s.replace(/[^A-Za-z0-9+/]/g, "");
    if (!s) return null;
    while (s.length % 4) s += "=";
    const binary = atob(s);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  } catch (e) {
    return null;
  }
};

window.generateE2EEKey = function () {
  if (!window.crypto || !window.crypto.getRandomValues) {
    throw new Error("当前浏览器不支持安全随机数");
  }
  const bytes = new Uint8Array(window.E2EE_KEY_BYTES);
  window.crypto.getRandomValues(bytes);
  return window.bytesToBase64Url(bytes);
};

window.normalizeE2EEKey = function (input) {
  let s = String(input || "").trim();
  if (!s) return "";
  const hashIdx = s.indexOf("#");
  if (hashIdx >= 0) {
    const params = new URLSearchParams(s.slice(hashIdx + 1));
    const fromHash = params.get("key") || params.get("k");
    if (fromHash) s = fromHash;
  }
  const bytes = window.base64UrlToBytes(s.trim());
  if (!bytes || bytes.length !== window.E2EE_KEY_BYTES) return "";
  return window.bytesToBase64Url(bytes);
};

window.extractE2EEKeyFromHash = function (hash) {
  const params = new URLSearchParams(String(hash || "").replace(/^#/, ""));
  return window.normalizeE2EEKey(params.get("key") || params.get("k") || "");
};

// 仅上传不可逆校验值，原始 E2EE 密钥不经过后端
window.computeE2EEVerifier = async function (keyBase64Url) {
  const normalized = window.normalizeE2EEKey(keyBase64Url);
  if (!normalized || !window.crypto || !window.crypto.subtle) return "";
  try {
    const data = new TextEncoder().encode("live-xn-e2ee-v1:" + normalized);
    const digest = await window.crypto.subtle.digest("SHA-256", data);
    return Array.from(new Uint8Array(digest))
      .map(b => b.toString(16).padStart(2, "0"))
      .join("");
  } catch (e) {
    return "";
  }
};

window.loadHostE2EEKey = function (sessionId) {
  if (!sessionId) return "";
  try {
    const raw = localStorage.getItem("live_xn_e2ee_key:" + sessionId);
    const normalized = window.normalizeE2EEKey(raw);
    if (normalized) return normalized;
    if (raw) localStorage.removeItem("live_xn_e2ee_key:" + sessionId);
  } catch (e) {}
  return "";
};

window.saveHostE2EEKey = function (sessionId, key) {
  if (!sessionId) return false;
  try {
    localStorage.setItem("live_xn_e2ee_key:" + sessionId, key);
    return true;
  } catch (e) {
    return false;
  }
};

window.isE2EESupported = function () {
  const hasTransform = !!(
    window.RTCRtpScriptTransform ||
    (window.RTCRtpSender && window.RTCRtpSender.prototype &&
      window.RTCRtpSender.prototype.createEncodedStreams)
  );
  const livekitOk = !window.LivekitClient || (
    typeof window.LivekitClient.isE2EESupported === "function" &&
    window.LivekitClient.isE2EESupported()
  );
  return !!(
    window.Worker &&
    window.crypto &&
    window.crypto.getRandomValues &&
    hasTransform &&
    livekitOk
  );
};

window.createEncryptedRoom = async function (roomOptions, keyBase64Url) {
  if (!window.isE2EESupported() || !window.LivekitClient ||
      typeof window.LivekitClient.ExternalE2EEKeyProvider !== "function") {
    throw new Error("当前浏览器不支持加密直播，请使用新版 Chrome");
  }
  const normalized = window.normalizeE2EEKey(keyBase64Url);
  const bytes = window.base64UrlToBytes(normalized);
  if (!bytes) throw new Error("加密密钥无效");
  const keyProvider = new window.LivekitClient.ExternalE2EEKeyProvider();
  const keyBuffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
  await keyProvider.setKey(keyBuffer);
  const worker = new Worker("/static/js/livekit-client.e2ee.worker.js");
  const options = Object.assign({}, roomOptions || {}, {
    e2ee: { keyProvider: keyProvider, worker: worker }
  });
  const room = new window.LivekitClient.Room(options);
  if (typeof room.setE2EEEnabled !== "function") {
    try { worker.terminate(); } catch (e) {}
    throw new Error("当前浏览器不支持加密直播，请使用新版 Chrome");
  }
  return { room: room, worker: worker };
};
