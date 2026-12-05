"""Idle screen and its independent Codex quota sampler."""
import http.client
import json
import time

from PIL import Image, ImageColor, ImageDraw

from admin import ROOT


def read_stick(path):
    connection = http.client.HTTPConnection("192.168.75.1", 8772, timeout=2)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return json.load(response) if response.status == 200 else {}
    except (OSError, ValueError, http.client.HTTPException):
        return {}
    finally:
        connection.close()


def stick_status():
    status = read_stick("/api/status")
    network = read_stick("/api/network-extra")
    if not status and not network:
        return {}
    cell = status.get("cellular", {})
    today = network.get("today")
    return {
        "down": cell.get("down_mb_s"),
        "up": cell.get("up_mb_s"),
        "signal": (network.get("radio") or {}).get("dbm"),
        "remaining": (network.get("quota") or {}).get("estimated"),
        "today": today["down"] + today["up"] if today else None,
        "delay": network.get("latency_ms"),
        "temp": status.get("system", {}).get("soc_c"),
    }


def codex_quota():
    config = ROOT / "bin/data"
    providers = json.loads((config / "providers.json").read_text())["providers"]
    codex = next((row for row in providers if row.get("id") == "codex"), {})
    logins = json.loads((config / "logins.json").read_text())
    pinned = codex.get("keepLoginAs") if codex.get("keepLogin") else None
    host, port = json.loads((config / "gateway.json").read_text())["addr"].rsplit(":", 1)
    connection = http.client.HTTPConnection(host, int(port), timeout=2, source_address=("127.0.0.1", 0))
    try:
        connection.request("GET", "/v1/magpie/quotas?provider=codex")
        response = connection.getresponse()
        if response.status != 200:
            return []
        accounts = json.load(response)["data"]
    finally:
        connection.close()
    by_user = {row["user"].casefold(): row for row in accounts if row.get("user")}
    rows = []
    seen = set()
    for login in logins:
        user = login.get("user") or ""
        identity = user.casefold()
        if login.get("agent") != "codex" or not identity or identity in seen:
            continue
        seen.add(identity)
        windows = {row["name"]: row.get("remaining") for row in by_user.get(identity, {}).get("windows", [])
                   if isinstance(row.get("remaining"), (int, float))}
        rows.append({
            "user": user.split("@", 1)[0][:3] + "***",
            "current": pinned and pinned in (login.get("id"), user),
            "short": windows.get("5 hours"),
            "long": windows.get("7 days"),
        })
    return sorted(rows, key=lambda row: not row["current"])



class OverviewSampler:
    def __init__(self):
        self.quota = []
        self.status = {}
        self.rates = None

    @property
    def stick(self):
        status, rates = self.status, self.rates
        if rates is None or (not status and not rates):
            return status
        return {**status, "down": rates.get("down_mb_s"), "up": rates.get("up_mb_s")}

    def sample_rates(self):
        while True:
            started = time.monotonic()
            self.rates = read_stick("/api/cellular-rate")
            time.sleep(max(0, 3 - (time.monotonic() - started)))

    def run(self):
        next_quota = 0
        while True:
            self.status = stick_status()
            now = time.monotonic()
            if now >= next_quota:
                try:
                    self.quota = codex_quota()
                except (OSError, ValueError, KeyError, http.client.HTTPException):
                    self.quota = []
                next_quota = now + 20
            time.sleep(8)


def draw_bold_text(draw, x, y, value, font, color, anchor):
    # Add weight horizontally so small Chinese glyphs retain their vertical spacing.
    direction = -1 if anchor.startswith("r") else 1
    draw.text((x + direction, y), value, font=font,
              fill=(*ImageColor.getrgb(color), 185), anchor=anchor)
    draw.text((x, y), value, font=font, fill=color, anchor=anchor)


# Neutral grays follow the approved reference. Blue is used as a status ink.
SIZE = (320, 240)
PAPER, INK, MUTED = "#111620", "#ffffff", "#e7efff"
HEADER, FOOTER = "#171e2b", "#202a3a"
BLUE, LINE = "#9bc6ff", "#7f8796"
GREEN, CYAN, YELLOW = "#71ffa5", "#7affff", "#ffe36c"
ORANGE, RED, VIOLET = "#ffb066", "#ff8299", "#d5b6ff"


def text_at(draw, fonts, x, y, value, size, color=INK, anchor="lt"):
    draw_bold_text(draw, x, y, str(value), fonts[size], color, anchor)


def fit_text(draw, font, value, width):
    def fits(text):
        left, _, right, _ = draw.textbbox((0, 0), text, font=font)
        return max(right - min(0, left), draw.textlength(text, font=font)) + 1 <= width

    if fits(value):
        return value
    while value and not fits(value + "…"):
        value = value[:-1]
    return value + "…"


def signal_icon(d, x, y, signal):
    level = int(signal.split()[0]) if signal else None
    bars = 0 if level is None else 1 + sum(level >= threshold for threshold in (-75, -60))
    for index, height in enumerate((5, 9, 14)):
        left = x + 6 * index
        d.rectangle((left, y-height, left+3, y-1), fill=INK if index < bars else "#4a505b")


def wifi_icon(d, x, y, connected):
    color = BLUE if connected else LINE
    for points in (
        ((0, 5), (0, 3), (3, 3), (3, 1), (8, 1), (8, 0), (13, 0),
         (13, 1), (18, 1), (18, 3), (21, 3), (21, 5)),
        ((4, 9), (4, 7), (8, 7), (8, 5), (13, 5), (13, 7), (17, 7), (17, 9)),
    ):
        d.line([(x+a, y+b) for a, b in points], fill=color, width=2)
    d.rectangle((x+9, y+11, x+12, y+14), fill=color)


def latency_display(latency):
    if latency is None:
        return "延迟 —", MUTED
    if latency < 0:
        return "延迟 超时", RED
    if latency < 60:
        color = GREEN
    elif latency < 100:
        color = CYAN
    elif latency < 150:
        color = YELLOW
    elif latency < 250:
        color = ORANGE
    else:
        color = RED
    return f"延迟 {latency} ms", color


def screen(fonts, status):
    clock, _, _, _, address, signal, _, _, ssid, latency = status
    image = Image.new("RGB", SIZE, PAPER)
    d = ImageDraw.Draw(image, "RGBA")
    d.rectangle((0, 0, 319, 40), fill=HEADER)
    signal_icon(d, 13, 28, signal)
    name = ssid or ("Wi-Fi 已连接" if address else "Wi-Fi 未连接")
    text_at(d, fonts, 37, 4, fit_text(d, fonts[18], name, 176), 18)
    text_at(d, fonts, 37, 26, address or "—", 13, MUTED)
    wifi_icon(d, 215, 8, bool(ssid or address))
    text_at(d, fonts, 307, 3, clock, 24, INK, "rt")
    label, color = latency_display(latency)
    text_at(d, fonts, 307, 28, label, 13, color, "rt")
    return image, d


def footer(d, fonts, status, recent_ms, recent_caller=None):
    _, cpu, memory, temp, _, _, proxy, tailnet, _, _ = status
    duration = "—" if recent_ms is None else (
        f"{recent_ms / 1000:.1f}s" if recent_ms >= 1000 else f"{recent_ms:.0f}ms")
    d.rounded_rectangle((10, 200, 309, 219), radius=5, fill=FOOTER)
    for left, right, label, value, color in (
        (17, 75, "CPU", f"{cpu}%", CYAN), (89, 149, "内存", f"{memory}%", VIOLET),
        (163, 225, "温度", f"{temp:.0f}°C", ORANGE), (239, 303, "最近", duration, BLUE),
    ):
        value_width = right - left - 27
        size = 14 if d.textlength(value, font=fonts[14]) <= value_width else 12
        text_at(d, fonts, left, 210, label, 12, MUTED, "lm")
        text_at(d, fonts, right, 210, fit_text(d, fonts[size], value, value_width), size,
                color, "rm")
    d.rectangle((12, 227, 15, 230), fill=GREEN if tailnet == "在线" else LINE)
    text_at(d, fonts, 20, 224, f"Tailscale {tailnet}", 11, MUTED)
    if recent_caller:
        text_at(d, fonts, 116, 224, fit_text(d, fonts[11], proxy, 76), 11, MUTED)
        caller = fit_text(d, fonts[11], f"最近 {recent_caller}", 110)
        text_at(d, fonts, 307, 224, caller, 11, BLUE, "rt")
    else:
        text_at(d, fonts, 307, 224, fit_text(d, fonts[11], proxy, 165), 11, MUTED, "rt")


def render_overview(fonts, status, stick, quota, recent_ms=None, recent_caller=None):
    image, d = screen(fonts, status)

    def text(x, y, value, size, color=INK, anchor="lt"):
        text_at(d, fonts, x, y, value, size, color, anchor)

    def metric(key, fmt):
        value = stick.get(key)
        return fmt.format(value) if value is not None else "—"

    text(14, 52, "JZ07U", 18)
    text(143, 56, metric("signal", "{:.0f} dBm") if stick else "离线", 12, MUTED, "rt")
    remaining = stick.get("remaining")
    text(14, 78, "估算剩余" if remaining is not None else "剩余流量", 13, MUTED)
    # The carrier allowance uses the console's binary GB conversion.
    amount = "—" if remaining is None else f"{remaining / 1024**3:.3f}"
    size = 32 if d.textlength(amount, font=fonts[32]) <= 99 else 24
    amount = fit_text(d, fonts[size], amount, 100)
    text(14, 109, amount, size, BLUE, "lm")
    if remaining is not None:
        unit_x = 20 + round(d.textlength(amount, font=fonts[size]))
        text(unit_x, 115, "GB", 14, MUTED, "lm")

    used = stick.get("today")
    today = "—"
    if used is not None:
        if used < 1e6:
            today = f"{used / 1e3:.1f} KB"
        elif used < 1e9:
            today = f"{used / 1e6:.1f} MB"
        else:
            today = f"{used / 1e9:.2f} GB"
    text(14, 136, "今日已用", 12, MUTED, "lm")
    text(143, 136, fit_text(d, fonts[14], today, 76), 14, INK, "rm")

    for y, label, key, color in ((156, "下行", "down", CYAN), (173, "上行", "up", VIOLET)):
        rate = metric(key, "{:.1f}" if (stick.get(key) or 0) >= 100 else "{:.3f}")
        if rate != "—":
            rate += " MB/s"
        text(14, y, label, 12, MUTED, "lm")
        text(143, y, fit_text(d, fonts[14], rate, 100), 14, color if rate != "—" else MUTED, "rm")

    text(14, 184, metric("delay", "{:.0f} ms"), 11, MUTED)
    text(143, 184, metric("temp", "{:.0f}°C"), 11, ORANGE if stick.get("temp") is not None else MUTED, "rt")

    text(174, 52, "Codex", 18)
    text(263, 81, "5 小时", 12, MUTED, "rm")
    text(305, 81, "7 天", 12, MUTED, "rm")
    for y, account in zip((110, 139, 168), quota):
        current = account["current"]
        if current:
            d.ellipse((172, y-2, 176, y+2), fill=BLUE)
        user = account["user"]
        name_size = 14 if d.textlength(user, font=fonts[14]) < 47 else 13
        text(183, y, fit_text(d, fonts[name_size], user, 48), name_size, BLUE if current else INK, "lm")
        for x, key in ((263, "short"), (305, "long")):
            value = account[key]
            label = "—" if value is None else f"{value:.1f}".rstrip("0").rstrip(".") + "%"
            size = 14 if d.textlength(label, font=fonts[14]) < 32 else 12
            text(x, y, fit_text(d, fonts[size], label, 32), size,
                 BLUE if current and value is not None else INK if value is not None else MUTED, "rm")
    if not quota:
        text(174, 112, "额度暂不可读", 12, MUTED)
    footer(d, fonts, status, recent_ms, recent_caller)
    return image
