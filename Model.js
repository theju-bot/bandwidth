function formatBytes(bytes, decimals) {
  var b = Number(bytes);
  if (!isFinite(b) || b <= 0) return "0 B";
  var units = ["B", "KB", "MB", "GB", "TB"];
  var i = 0;
  while (b >= 1024 && i < units.length - 1) {
    b /= 1024.0;
    i++;
  }
  if (i === 0) return b.toFixed(0) + " " + units[i];
  var dec = (typeof decimals === "number" && isFinite(decimals) && decimals >= 0)
    ? Math.floor(decimals)
    : (b < 10 ? 1 : 0);
  return b.toFixed(dec) + " " + units[i];
}

function formatSpeed(bytesPerSec) {
  var b = Number(bytesPerSec);
  if (!isFinite(b) || b <= 0) return "0 B/s";
  var units = ["B/s", "KB/s", "MB/s", "GB/s"];
  var i = 0;
  while (b >= 1024 && i < units.length - 1) {
    b /= 1024.0;
    i++;
  }
  return (i === 0 ? b.toFixed(0) : b.toFixed(b < 10 ? 1 : 0)) + " " + units[i];
}

function formatDate(dateStr, isToday) {
  if (isToday) return "Today";
  if (!dateStr) return "";
  var s = String(dateStr);
  if (!/^\d{4}-\d{1,2}-\d{1,2}$/.test(s)) return s;
  var parts = s.split("-");
  var months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var y = parseInt(parts[0], 10);
  var m = parseInt(parts[1], 10) - 1;
  var d = parseInt(parts[2], 10);
  if (!isNaN(y) && !isNaN(m) && !isNaN(d) && m >= 0 && m < 12 && d >= 1 && d <= 31) {
    return months[m] + " " + d;
  }
  return s;
}

function pushHistorySample(history, value, maxSamples) {
  var limit = (typeof maxSamples === "number" && isFinite(maxSamples) && maxSamples > 0)
    ? Math.floor(maxSamples)
    : 20;
  var arr = Array.isArray(history) ? history.slice() : [];
  var v = Number(value);
  if (!isFinite(v) || v < 0) v = 0;
  arr.push(v);
  if (arr.length > limit) {
    arr = arr.slice(arr.length - limit);
  }
  return arr;
}

function pushHistoryWindow(entries, value, nowMs, windowMs, maxSamples) {
  var win = (typeof windowMs === "number" && isFinite(windowMs) && windowMs > 0)
    ? windowMs
    : 30000;
  var limit = (typeof maxSamples === "number" && isFinite(maxSamples) && maxSamples > 0)
    ? Math.floor(maxSamples)
    : 20;
  var t = (typeof nowMs === "number" && isFinite(nowMs)) ? nowMs : Date.now();
  var cutoff = t - win;
  var list = Array.isArray(entries) ? entries : [];
  var kept = [];
  for (var i = 0; i < list.length; i++) {
    var item = list[i];
    if (item && typeof item.t === "number" && isFinite(item.t) && item.t >= cutoff && item.t <= t) {
      var prevV = Number(item.v);
      kept.push({ t: item.t, v: isFinite(prevV) && prevV > 0 ? prevV : 0 });
    }
  }
  var v = Number(value);
  if (!isFinite(v) || v < 0) v = 0;
  kept.push({ t: t, v: v });
  if (kept.length > limit) {
    kept = kept.slice(kept.length - limit);
  }
  return kept;
}

function historyValues(entries) {
  var list = Array.isArray(entries) ? entries : [];
  var vals = [];
  for (var i = 0; i < list.length; i++) {
    var item = list[i];
    var v = Number(item && typeof item === "object" ? item.v : item);
    vals.push(isFinite(v) && v > 0 ? v : 0);
  }
  return vals;
}

function dateIconGlyph() {
  return "󰃭";
}

function appIconGlyph(name) {
  var s = String(name || "").trim().toLowerCase();
  if (!s) return "󰆧";

  if (s.indexOf("uget") !== -1 || s.indexOf("qbittorrent") !== -1 ||
      s.indexOf("transmission") !== -1 || s.indexOf("deluge") !== -1 ||
      s.indexOf("aria2") !== -1) {
    return "󰇚";
  }
  if (s.indexOf("antigravity") !== -1) return "󰝨";
  if (s.indexOf("codex") !== -1 || s.indexOf("copilot") !== -1 ||
      s.indexOf("claude") !== -1 || s.indexOf("gemini") !== -1 ||
      s.indexOf("openai") !== -1) {
    return "󰚩";
  }
  if (s.indexOf("zen") !== -1) return "󰖟";
  if (s.indexOf("firefox") !== -1 || s.indexOf("librewolf") !== -1 ||
      s.indexOf("waterfox") !== -1) {
    return "󰈹";
  }
  if (s.indexOf("chrome") !== -1 || s.indexOf("chromium") !== -1 ||
      s.indexOf("brave") !== -1 || s.indexOf("vivaldi") !== -1 ||
      s.indexOf("edge") !== -1) {
    return "󰊯";
  }
  if (s === "code" || s.indexOf("code-") === 0 || s.indexOf("vscode") !== -1 ||
      s.indexOf("codium") !== -1 || /\bcode\b/.test(s)) {
    return "󰨞";
  }
  if (s.indexOf("pacman") !== -1 || s.indexOf("yay") !== -1 ||
      s.indexOf("paru") !== -1 || s.indexOf("pamac") !== -1) {
    return "󰮮";
  }
  if (s === "git" || s === "gh" || s.indexOf("git-") === 0 || s.indexOf("github") !== -1) {
    return "󰊤";
  }
  if (s.indexOf("curl") !== -1 || s.indexOf("wget") !== -1 || s.indexOf("http") !== -1) {
    return "󰌹";
  }
  if (s.indexOf("rclone") !== -1 || s.indexOf("rsync") !== -1 ||
      s.indexOf("syncthing") !== -1 || s.indexOf("nextcloud") !== -1) {
    return "󰅦";
  }
  if (s === "ssh" || s === "sshd" || s === "scp" || s === "sftp" ||
      s === "mosh" || s.indexOf("ssh-") === 0 || s.indexOf("openssh") !== -1) {
    return "󰣀";
  }
  if (s.indexOf("docker") !== -1 || s.indexOf("podman") !== -1 ||
      s.indexOf("containerd") !== -1) {
    return "󰡨";
  }
  if (s.indexOf("python") !== -1 || s === "pip" || s.indexOf("pip3") === 0 || s === "uv") {
    return "󰌠";
  }
  if (s === "node" || s.indexOf("nodejs") !== -1 || s === "npm" ||
      s === "pnpm" || s === "yarn" || s === "bun" || s === "deno") {
    return "󰎙";
  }
  if (s.indexOf("tailscale") !== -1 || s.indexOf("wireguard") !== -1 ||
      s.indexOf("openvpn") !== -1 || s.indexOf("networkmanager") !== -1 ||
      s.indexOf("avahi") !== -1) {
    return "󰖂";
  }
  if (s.indexOf("steam") !== -1 || s.indexOf("lutris") !== -1) return "󰓓";
  if (s.indexOf("spotify") !== -1 || s.indexOf("ncspot") !== -1) return "󰓇";
  if (s.indexOf("discord") !== -1 || s.indexOf("vesktop") !== -1) return "󰙯";
  if (s.indexOf("telegram") !== -1) return "";

  return "󰆧";
}
