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
