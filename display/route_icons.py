"""Small transparent icons derived from the management console's route logos."""
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw

ASSETS = Path(__file__).with_name("provider-logos")
BRANDS = {
    "magpie": "Magpie", "codex": "Codex", "openai": "OpenAI", "deepseek": "DeepSeek", "workbuddy": "WorkBuddy",
    "claude": "Claude", "claude-code": "Claude Code", "gemini": "Gemini", "gemini-cli": "Gemini CLI",
    "openrouter": "OpenRouter", "siliconflow": "SiliconFlow", "cursor": "Cursor", "opencode": "OpenCode",
}
ALIASES = {"claudecode": "claude-code", "geminicli": "gemini-cli", "dsh": "deepseek",
           "deepseek-harness": "deepseek", "workbuddy-ai": "workbuddy",
           "workbuddy-local": "workbuddy", "siliconcloud": "siliconflow"}


def brand(value):
    normalized = (value or "").strip().lower().replace(" ", "-")
    return ALIASES.get(normalized, normalized)


def provider_brand(provider, model):
    name = brand(provider)
    if name:
        return name
    prefix, slash, _ = model.partition("/")
    if slash:
        return brand(prefix)
    return "codex" if model.startswith("gpt-") else ""


@lru_cache
def badge(name, size):
    if name not in BRANDS:
        return None
    try:
        with Image.open(ASSETS / f"{name}.png") as original:
            icon = original.convert("RGBA")
    except OSError:
        return None

    if name == "codex":
        # Its original raster has a white tile. Strip only the white connected to the edge.
        for x in range(icon.width):
            for y in (0, icon.height - 1):
                r, g, b, alpha = icon.getpixel((x, y))
                if min(r, g, b) >= 245 and alpha >= 245:
                    ImageDraw.floodfill(icon, (x, y), (0, 0, 0, 0), thresh=28)
        for y in range(1, icon.height - 1):
            for x in (0, icon.width - 1):
                r, g, b, alpha = icon.getpixel((x, y))
                if min(r, g, b) >= 245 and alpha >= 245:
                    ImageDraw.floodfill(icon, (x, y), (0, 0, 0, 0), thresh=28)
        bounds = icon.getchannel("A").getbbox()
        if bounds:
            icon = icon.crop(bounds)
    elif name in {"opencode", "openrouter", "cursor", "openai", "magpie"}:
        symbol = Image.new("RGBA", icon.size, "#d7e7f8")
        symbol.putalpha(icon.getchannel("A"))
        icon = symbol

    icon.thumbnail((size, size), Image.Resampling.LANCZOS)
    result = Image.new("RGBA", (size, size))
    result.paste(icon, ((size - icon.width) // 2, (size - icon.height) // 2))
    return result


def paste_badge(image, name, x, y, size):
    icon = badge(name, size)
    if icon is None:
        return False
    image.paste(icon, (x, y), icon)
    return True
