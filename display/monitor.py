"""Display the Pi's own live Magpie routes and system data on the landscape LCD."""
import http.client
import json
import math
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from PIL import Image, ImageColor, ImageDraw

from tft_driver import load_font, make_device

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from admin import ROOT, display_remote_routes, proxy_node, routes, settings
from magpie_sprite import flying, perched, stamp
from overview import BLUE, CYAN, INK, MUTED, PAPER, RED, fit_text, footer, screen, text_at
from route_icons import brand, paste_badge, provider_brand
from route_reflow import CENTER_X, RouteReflow, smoothstep, targets

FLIGHT_SECONDS = 0.9
FINISHED_SECONDS = 1.35
NORMAL_FPS = 18
IDLE_FRAME_SECONDS = 0.1
PAGE_FADE_SECONDS = 0.28
CONTENT_BOX = (0, 42, 320, 196)
GRAPH_BOX = (0, 63, 320, 196)
ROUTE_SECONDS = 0.45
LATENCY_SECONDS = 5
EFFORT_LABELS = {
    "none": "关", "minimal": "微", "low": "低", "medium": "中",
    "high": "高", "xhigh": "极高", "max": "最高", "ultra": "超高",
}
MAX_ROUTE_ROWS = 8


def thermal_frame_rate(temperature, previous):
    if temperature >= 65 or (previous == 8 and temperature > 61):
        return 8
    if temperature >= 58 or (previous < NORMAL_FPS and temperature > 55):
        return 12
    return NORMAL_FPS


def read_cpu():
    ticks = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    return sum(ticks), sum(ticks[3:5])


def system_status(previous):
    total, idle = read_cpu()
    elapsed = total - previous[0]
    cpu = round(100 * (1 - (idle - previous[1]) / elapsed)) if elapsed > 0 else 0
    mem = {k: int(v.split()[0]) for k, _, v in
           (line.partition(':') for line in Path('/proc/meminfo').read_text().splitlines())
           if k in ('MemTotal', 'MemAvailable')}
    memory = round(100 * (1 - mem['MemAvailable'] / mem['MemTotal']))
    temperature = int(Path('/sys/class/thermal/thermal_zone0/temp').read_text()) / 1000
    network = subprocess.run(['ip', '-j', '-4', 'addr', 'show', 'dev', 'wlan0'],
                             capture_output=True, timeout=1)
    address = next((a['local'] for link in json.loads(network.stdout or '[]')
                    for a in link.get('addr_info', []) if a.get('scope') == 'global'), '')
    wireless = next((line.split(':', 1)[1].split() for line in Path('/proc/net/wireless').read_text().splitlines()
                     if line.lstrip().startswith('wlan0:')), [])
    try:
        wifi_connected = Path('/sys/class/net/wlan0/carrier').read_text().strip() == '1'
    except OSError:
        wifi_connected = False
    signal = f"{int(float(wireless[2]))} dBm" if wifi_connected and len(wireless) > 2 else ''
    ssid = ''
    if wifi_connected:
        try:
            wifi = subprocess.run(['nmcli', '-t', '-e', 'no', '-f', 'IN-USE,SSID', 'device',
                                   'wifi', 'list', 'ifname', 'wlan0', '--rescan', 'no'],
                                  capture_output=True, text=True, timeout=1)
            ssid = next((line[2:] for line in wifi.stdout.splitlines() if line.startswith('*:')), '')
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        address = ''
    proxy = re.sub(r'^[\U0001f1e6-\U0001f1ff]{2}\s*', '', proxy_node() or '代理未就绪')
    tailnet = '状态未知'
    try:
        result = subprocess.run(['tailscale', 'status', '--json', '--peers=false'], capture_output=True, check=False, timeout=1)
        data = json.loads(result.stdout)
        tailnet = '在线' if data.get('BackendState') == 'Running' and data.get('Self', {}).get('Online') else '未连接'
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return (total, idle), (datetime.now().strftime('%H:%M'), cpu, memory, temperature, address, signal, proxy, tailnet, ssid)


class RouteAnimation:
    def __init__(self):
        self.started = {}
        self.finished = {}
        self.finished_sequences = {}

    def update(self, rows, now):
        if rows is None:
            self.started.clear()
            self.finished.clear()
            return None
        active = {}
        for row in rows:
            key = row['id']
            if row['done']:
                source = row['source']
                previous = self.finished_sequences.get(source)
                if key in self.started or (previous is not None and row['sequence'] > previous):
                    prior = self.started.get(key)
                    if prior and prior[0] == 'reply':
                        row = {**row, 'return_began': prior[1]}
                    self.finished[key] = (row, now)
                continue
            phase = 'reply' if row['answering'] else 'send'
            previous = self.started.get(key)
            active[key] = previous if previous and previous[0] == phase else (phase, now)
        self.started = {key: active[key] for key in self.started if key in active} | active
        for row in rows:
            source = row['source']
            self.finished_sequences[source] = max(self.finished_sequences.get(source, 0), row['sequence'])
        self.finished = {k: v for k, v in self.finished.items() if now - v[1] < FINISHED_SECONDS}
        return [row for row in rows if not row['done']]

    def entries(self, active, now):
        if active:
            rows = {row['id']: row for row in active}
            return [(rows[key], phase, began) for key, (phase, began) in
                    list(self.started.items())[:MAX_ROUTE_ROWS]]
        if self.finished:
            row, began = next(reversed(self.finished.values()))
            status = row['status']
            phase = 'complete' if isinstance(status, int) and 200 <= status < 300 else 'failed'
            return [(row, phase, began)]
        return []


class RouteTrack(NamedTuple):
    entry: tuple
    points: list
    accent: str
    opacity: float


@lru_cache(maxsize=192)
def label_sprites(font_items, style, caller, model, effort, agent, provider):
    fonts = dict(font_items)
    layer = Image.new("RGBA", (320, 76))
    d = ImageDraw.Draw(layer)
    y = 48

    def text(x, py, value, size, color=INK, anchor='lt'):
        text_at(d, fonts, x, py, value, size, color, anchor)

    if style == 0:
        top = y - 45
        caller_x = 35 if paste_badge(layer, agent, 13, top+1, 16) else 13
        text(caller_x, top, fit_text(d, fonts[24], caller, 145-caller_x), 24)
        size = 22 if d.textlength(model, font=fonts[22]) < 134 else 18
        model = fit_text(d, fonts[size], model, 134)
        icon_x = 303 - round(d.textlength(model, font=fonts[size])) - 20
        paste_badge(layer, provider, icon_x, top+1, 16)
        text(307, top, model, size, INK, 'rt')
        if effort:
            text(307, top+26, f'思考 {effort}', 11, BLUE, 'rt')
    else:
        glyph, font_size, model_edge, size = (14, 15, 213, 13) if style == 1 else (11, 12, 199, 11)
        agent_x = 31 if paste_badge(layer, agent, 12, y-glyph//2, glyph) else 12
        text(agent_x, y, fit_text(d, fonts[font_size], caller, 85-agent_x), font_size, anchor='lm')
        has_provider = paste_badge(layer, provider, model_edge+2, y-glyph//2, glyph)
        model_x = model_edge + (glyph+6 if has_provider else 3)
        width = 308 - model_x
        if effort:
            width -= round(d.textlength(effort, font=fonts[11])) + 6
            text(307, y, effort, 11, BLUE, 'rm')
        if style == 1 and ' ' in model and '…' in fit_text(d, fonts[size], model, width):
            head, _, tail = model.rpartition(' ')
            for offset, part in ((-7, head), (7, tail)):
                text(model_x, y+offset, fit_text(d, fonts[15], part, width), 15, INK, 'lm')
        else:
            text(model_x, y, fit_text(d, fonts[size], model, width), size, INK, 'lm')

    parts = []
    for left, right in ((0, 146), (146, 320)):
        side = layer.crop((left, 0, right, layer.height))
        l, t, r, b = side.getchannel("A").getbbox()
        sprite = side.crop((l, t, r, b))
        parts.append((sprite, l + left, t - y))
    return parts


def draw_labels(image, fonts, style, lane):
    route = lane.entry[0]
    caller = route.get('caller') or '未知来源'
    requested = route.get('model') or '分配模型中'
    model = requested.removeprefix('codex/')
    if model.startswith('gpt-'):
        model = 'GPT-' + model[4:].replace('-', ' ').title()
    upstream = route.get('provider')
    fallback = route.get('fallback')
    if fallback:
        requested = fallback
        upstream, _, fallback_id = fallback.partition('/')
        short = {
            'deepseek-v4.1-flash-1017': 'DeepSeek Flash',
            'glm-5.3-flash': 'GLM 5.3 Flash',
            'minimax-m3.1-flash': 'MiniMax Flash',
            'space-bunny': 'Space Bunny',
        }.get(fallback_id, fallback_id)
        model = '保底 ' + short
    args = (caller, model, EFFORT_LABELS.get(str(route.get('effort') or '').lower()),
            brand(route.get('agent')), provider_brand(upstream, requested))
    small = int(style)
    mix = style - small
    low = label_sprites(fonts, small, *args)
    high = label_sprites(fonts, small+1, *args) if mix else low
    placements = []
    for (before, ax, ay), (after, bx, by) in zip(low, high):
        sprite = before if mix < .5 else after
        x = round(ax+(bx-ax)*mix)
        y = round(lane.y+ay+(by-ay)*mix)
        placements.append((sprite, x, y))
    if lane.opacity < 1 and any(y < GRAPH_BOX[1] or y + sprite.height > GRAPH_BOX[3]
                                for sprite, _, y in placements):
        return
    for sprite, x, y in placements:
        mask = sprite.getchannel("A")
        if lane.opacity < 1:
            mask = mask.point(lambda value: round(value*lane.opacity))
        image.paste(sprite, (x, y), mask)


@lru_cache(maxsize=25)
def hub_sprite(width):
    if width == 34:
        return perched(False)
    base = perched(True)
    return base.resize((width, round(43*width/58)), Image.Resampling.NEAREST)


@lru_cache(maxsize=12)
def route_chrome(font_items, status, recent_ms, title, caption, active):
    fonts = dict(font_items)
    image, d = screen(fonts, status)
    text_at(d, fonts, 13, 46, title, 13)
    text_at(d, fonts, 307, 47, caption, 14, BLUE if active else MUTED, 'rt')
    footer(d, fonts, status, recent_ms)
    return image


def render_layout(fonts, status, active_count, entries, recent_ms=None, pose=None):
    font_items = tuple(fonts.items())
    gateways = {row.get('gateway') or '树莓派' for row, _, _ in entries}
    title = '实时路由'
    if len(gateways) == 1:
        gateway = next(iter(gateways))
        if gateway in ('Ubuntu', 'Win11'):
            title += f' · {gateway}'
    caption = '路由暂不可读' if active_count is None else f'{active_count} 个在途'
    if active_count and active_count > MAX_ROUTE_ROWS:
        caption += f' · +{active_count - MAX_ROUTE_ROWS}'
    elif entries and not active_count:
        caption = '已完成' if entries[0][1] == 'complete' else '请求失败'
    image = route_chrome(font_items, status, recent_ms, title, caption, bool(active_count)).copy()
    graph, lanes = pose if pose is not None else targets(entries)
    lanes = [lane for lane in lanes.values() if lane.opacity > 0]
    if not lanes:
        text_at(ImageDraw.Draw(image, "RGBA"), fonts, 160, 126,
                '等待请求' if active_count is not None else '等待网关恢复', 16, MUTED, 'mm')

    tracks = []
    if lanes:
        frame = image
        image = frame.copy()
        d = ImageDraw.Draw(image, "RGBA")
        hub_y, radius, caller_edge, model_edge = map(round, graph[:4])
        hub_left, hub_right = CENTER_X - radius, CENTER_X + radius
        path_top = math.floor(min(min(lane.y, lane.port) for lane in lanes)) - 3
        path_bottom = math.ceil(max(max(lane.y, lane.port) for lane in lanes)) + 4
        path_height = path_bottom - path_top
        path_width = model_edge - caller_edge + 1
        resolution = 3
        paths = Image.new("RGBA", (path_width * resolution, path_height * resolution))
        path_draw = ImageDraw.Draw(paths)
        # The horizontal curve factor belongs to the graph, so calculate it once per frame.
        curve = []
        for x in range(caller_edge, model_edge + 1):
            ratio = max(0, (hub_left-x)/(hub_left-caller_edge), (x-hub_right)/(model_edge-hub_right))
            curve.append(smoothstep(ratio))
        for lane in lanes:
            _, phase, _ = lane.entry
            accent, line = {
                'send': (BLUE, '#638bbb'),
                'reply': (CYAN, '#5598a1'),
                'complete': (CYAN, '#858e9e'),
                'failed': (RED, RED),
            }[phase]
            points = [(x, lane.port+(lane.y-lane.port)*factor)
                      for x, factor in enumerate(curve, caller_edge)]
            tracks.append(RouteTrack(lane.entry, points, accent, lane.opacity))

            # New lines grow out from the hub. Leaving lines retract before rows settle.
            left_end = hub_left - caller_edge
            right_start = hub_right - caller_edge
            left_start = left_end - round(left_end*lane.opacity)
            right_end = right_start + round((len(points)-1-right_start)*lane.opacity)
            fill = (*ImageColor.getrgb(line), round(255*lane.opacity))
            for branch in (points[left_start:left_end+1], points[right_start:right_end+1]):
                path_draw.line([((x-caller_edge)*resolution, round((y-path_top)*resolution))
                                for x, y in branch], fill=fill, width=round(8-3*max(0, graph.style-1)))
            if phase != 'complete' and lane.opacity >= .93:
                y = round(lane.y)
                d.rectangle((caller_edge-3, y-1, caller_edge-1, y+1), fill=accent)

        paths = paths.resize((path_width, path_height), Image.Resampling.LANCZOS)
        image.paste(paths, (caller_edge, path_top), paths)
        spacing = 15 if graph.style >= 1.5 else 23
        for lane in lanes:
            if lane.opacity < 1 and any(other.opacity == 1 and abs(other.y-lane.y)<spacing for other in lanes):
                continue
            draw_labels(image, font_items, graph.style, lane)
        compact = max(0, graph.style - 1)
        stamp(image, hub_sprite(round(58-24*compact)), CENTER_X, hub_y)
        if graph.style < 1.99:
            bg, fg = ImageColor.getrgb(PAPER), ImageColor.getrgb(MUTED)
            color = "#"+"".join(f"{round(a+(b-a)*(1-compact)):02x}" for a,b in zip(bg,fg))
            text_at(d, fonts, CENTER_X, hub_y+26, 'Magpie', 12, color, 'mt')
        frame.paste(image.crop(GRAPH_BOX), GRAPH_BOX[:2])
        image = frame
    return image, tracks


def flight_age(row, phase, began, now):
    if phase not in ('send', 'reply', 'complete'):
        return None
    if phase == 'complete':
        began = row.get('return_began', began)
    age = now - began
    return age if 0 <= age < FLIGHT_SECONDS else None


def flight_position(points, progress, returning, count):
    # Slow down at takeoff and landing, then lift over the center instead of vanishing at it.
    eased = progress * 0.45 + smoothstep(progress) * 0.55
    start, end = points[0][0] + 13, points[-1][0] - 13
    x = start + (1 - eased if returning else eased) * (end - start)
    index = int(x) - points[0][0]
    base_y = points[index][1] + (x - int(x)) * (points[index+1][1] - points[index][1])
    radius = 34 if count <= 3 else 25
    center = 1 - min(1, abs(x - CENTER_X) / radius)
    y = base_y - (23 if count <= 3 else 12) * smoothstep(center)
    return round(x), round(y)


def render(fonts, status, active_count, entries, now, recent_ms=None, layout=None):
    base, tracks = layout if layout is not None else render_layout(fonts, status, active_count, entries, recent_ms)
    image = base.copy()
    count = len(entries)
    for (row, phase, began), points, color, opacity in tracks:
        age = flight_age(row, phase, began, now)
        if age is not None:
            returning = phase in ('reply', 'complete')
            x, y = flight_position(points, age / FLIGHT_SECONDS, returning, count)
            wave = math.sin(age * math.tau * 5)
            wing = round(wave * 2)
            alpha = round(255 * opacity * min(1, age / 0.09, (FLIGHT_SECONDS-age) / 0.09))
            sprite = flying(wing, -1 if returning else 1, count > 3, color)
            y = max(GRAPH_BOX[1] + sprite.height//2, min(y, GRAPH_BOX[3] - (sprite.height+1)//2))
            stamp(image, sprite, x, y, alpha)
    return image


def transition_content(source, target, progress):
    """Keep live header/footer stable while transitioning the main content."""
    if progress >= 1:
        return target
    before, after = source.crop(CONTENT_BOX), target.crop(CONTENT_BOX)
    # Route membership changes use geometric reflow. Only whole pages fade through.
    backdrop = Image.new("RGB", before.size, PAPER)
    if progress < 0.38:
        body = Image.blend(before, backdrop, smoothstep(progress / 0.38))
    else:
        body = Image.blend(backdrop, after, smoothstep((progress - 0.38) / 0.62))
    result = target.copy()
    result.paste(body, CONTENT_BOX[:2])
    return result


def wlan_latency():
    """Measure direct public-network RTT, in ms. -1 means no reply."""
    try:
        probe = subprocess.run(
            ['ping', '-n', '-I', 'wlan0', '-c', '1', '-W', '2', '223.5.5.5'],
            capture_output=True, text=True, timeout=3,
        )
    except subprocess.TimeoutExpired:
        return -1
    except OSError:
        return None
    match = re.search(r'time[=<]([0-9.]+)\s*ms', probe.stdout)
    return round(float(match[1])) if match else -1


def last_local_request():
    """Seed the idle screen from recent usage when live trace history is empty."""
    try:
        with (ROOT / "bin/data/usage.jsonl").open("rb") as log:
            size = log.seek(0, 2)
            log.seek(max(0, size - 65536))
            lines = log.read().splitlines()
    except OSError:
        return (0, None, None)
    for line in reversed(lines):
        try:
            row = json.loads(line)
            caller, ms = row.get("callerKeyName"), row.get("ms")
            if not caller or not isinstance(ms, (int, float)) or not row.get("status"):
                continue
            end = datetime.fromisoformat(row["t"].replace("Z", "+00:00")).timestamp() + ms / 1000
            return (end, ms, "本机 Mac" if caller == "Mac 远程" else caller)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            continue
    return (0, None, None)


class Sampler:
    def __init__(self):
        self.rows = None
        self.route_known = False
        self.last_progress = time.monotonic()
        self.status = ('--:--', 0, 0, 0, '', '', '读取中', '读取中', '')
        self.recent = last_local_request()
        self.latency = None
        self.config = settings()

    def run(self):
        while True:
            now = time.monotonic()
            remote = display_remote_routes()
            try:
                local = routes(include_completed=True)
                for row in local:
                    row['source'] = f"pi:{row.pop('gateway_pid', None)}"
                    row['id'] = f"{row['source']}:{row['id']}"
                    if row['caller'] == 'Mac 远程':
                        row['caller'] = '本机 Mac'
                self.rows = local + remote
                self.route_known = True
            except (OSError, ValueError, KeyError, http.client.HTTPException):
                self.rows = remote or None
                self.route_known = False
            for row in self.rows or []:
                if not row['done'] or not isinstance(row.get('ms'), (int, float)) or not row.get('time'):
                    continue
                try:
                    ended = datetime.fromisoformat(row['time'].replace('Z', '+00:00')).timestamp() + row['ms'] / 1000
                except ValueError:
                    continue
                if ended > self.recent[0]:
                    self.recent = (ended, row['ms'], row.get('caller'))
            self.last_progress = time.monotonic()
            time.sleep(max(0, ROUTE_SECONDS - (time.monotonic() - now)))

    def sample_system(self):
        previous = read_cpu()
        while True:
            self.config = settings()
            try:
                previous, self.status = system_status(previous)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            time.sleep(self.config['interval'])


    def sample_latency(self):
        while True:
            started = time.monotonic()
            self.latency = wlan_latency() if self.status[4] else None
            time.sleep(max(0, LATENCY_SECONDS - (time.monotonic() - started)))


class DisplayMode:
    def __init__(self):
        self.route = False
        self.quiet_since = None

    def update(self, count, now, completed_at=None):
        if count:
            self.route = True
            self.quiet_since = None
        elif count is None:
            self.quiet_since = None
        else:
            if completed_at is not None:
                self.route = True
                if self.quiet_since is None or completed_at > self.quiet_since:
                    self.quiet_since = completed_at
            if self.route:
                if self.quiet_since is None:
                    self.quiet_since = now
                elif now - self.quiet_since >= 8:
                    self.route = False
        return self.route


if __name__ == '__main__':
    from magpie_watchdog import notify_watchdog
    from overview import OverviewSampler, render_overview

    display = make_device()
    fonts = {size: load_font(size) for size in (11, 12, 13, 14, 15, 16, 17, 18, 20, 21, 22, 24, 28, 32)}
    sampler = Sampler()
    threading.Thread(target=sampler.run, daemon=True).start()
    threading.Thread(target=sampler.sample_system, daemon=True).start()
    threading.Thread(target=sampler.sample_latency, daemon=True).start()
    overview = OverviewSampler()
    threading.Thread(target=overview.run, daemon=True).start()
    threading.Thread(target=overview.sample_rates, daemon=True).start()
    mode = DisplayMode()
    motion = RouteAnimation()
    reflow = RouteReflow()
    previous_mode = reported_mode = None
    last_frame = fade_from = None
    fade_at = 0
    completed_entries = []
    notified_at = 0
    previous_signature = None
    previous_layout_signature = None
    layout = None
    fps = NORMAL_FPS
    while True:
        now = time.monotonic()
        active = motion.update(sampler.rows, now)
        entries = motion.entries(active, now)
        count = None if active is None else len(active)
        completed_at = entries[0][2] if not count and entries else None
        show_route = mode.update(count if sampler.route_known else count or None, now, completed_at)
        if count or not show_route:
            completed_entries = []
        elif entries:
            completed_entries = entries
        elif completed_entries:
            entries = completed_entries
        status, config = sampler.status, sampler.config
        thermal_fps = thermal_frame_rate(status[3], fps)
        if thermal_fps != fps:
            print(f"Display thermal limit: {thermal_fps} fps at {status[3]:.1f} C", flush=True)
            fps = thermal_fps
        status = (*status, sampler.latency if status[4] else None)
        animated = any(flight_age(row, phase, began, now) is not None for row, phase, began in entries)
        _, recent_ms, recent_caller = sampler.recent
        layout_signature = (status, count, recent_ms, [
            (row['id'], row['model'], row.get('gateway'), row.get('caller'), row.get('agent'),
             row.get('provider'), row.get('effort'), row.get('fallback'), phase) for row, phase, _ in entries
        ])
        pose, reflowing = (None, False)
        if show_route:
            pose, reflowing = reflow.update(entries, now)
            if reflowing or layout_signature != previous_layout_signature:
                layout = render_layout(fonts, status, count, entries, recent_ms, pose=pose)
                previous_layout_signature = None if reflowing else layout_signature
        quota = overview.quota
        stick = {} if show_route else overview.stick
        if last_frame is not None and show_route != previous_mode:
            fade_from, fade_at = last_frame, now
            if not show_route:
                reflow = RouteReflow()
                previous_layout_signature = None
        previous_mode = show_route
        signature = (show_route, config['orientation'],
                     (layout_signature, animated, reflowing) if show_route else (status, stick, quota, recent_ms, recent_caller))
        moving = (show_route and (animated or reflowing)) or fade_from is not None
        if moving or signature != previous_signature:
            target = (render(fonts, status, count, entries, now, recent_ms, layout) if show_route
                      else render_overview(fonts, status, stick, quota, recent_ms, recent_caller))
            if fade_from is not None:
                progress = min(1.0, (now - fade_at) / PAGE_FADE_SECONDS)
                last_frame = transition_content(fade_from, target, progress)
                if progress >= 1:
                    fade_from = None
            else:
                last_frame = target
            frame = last_frame
            if config['orientation'] == 'flipped':
                frame = frame.transpose(Image.Transpose.ROTATE_180)
            display.display(frame)
            if fade_from is None and show_route != reported_mode:
                print(f"Screen mode: {'route' if show_route else 'overview'}", flush=True)
                reported_mode = show_route
            previous_signature = signature
        if now - notified_at >= 5 and now - sampler.last_progress < 20:
            notify_watchdog()
            notified_at = now
        interval = 1 / fps if moving else IDLE_FRAME_SECONDS
        time.sleep(max(0, interval - (time.monotonic() - now)))
