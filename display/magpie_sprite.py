"""Pixel sprites for the dark route display."""

from functools import lru_cache

from PIL import Image, ImageDraw

BLACK = "#090d14"
RIM = "#8ca0b9"
WHITE = "#ecf3fa"
PEARL = "#bfcfe2"
WING = "#243e64"
TEAL = "#4ba4a5"


@lru_cache(maxsize=2)
def perched(large):
    sprite = Image.new("RGBA", (34, 25))
    d = ImageDraw.Draw(sprite)
    # The long, tapered tail sits behind the white flank.
    d.polygon([(0, 21), (13, 14), (18, 12), (20, 16), (14, 19), (4, 22)],
              BLACK, outline=RIM)
    d.line([(3, 21), (11, 18), (17, 15)], fill=TEAL)
    d.line([(20, 17), (20, 22), (18, 23), (22, 23)], fill=RIM)
    d.line([(25, 18), (24, 22), (26, 22)], fill=RIM)
    d.polygon([(12, 12), (17, 8), (21, 7), (22, 4), (25, 2), (29, 2),
               (31, 4), (33, 6), (29, 7), (29, 12), (26, 17), (22, 20),
               (17, 20), (14, 18), (12, 16)], BLACK, outline=RIM)
    d.polygon([(18, 13), (21, 11), (24, 11), (27, 13), (25, 17), (22, 19),
               (17, 19), (15, 17)], WHITE)
    d.line([(17, 18), (20, 18), (23, 17)], fill=PEARL)
    d.polygon([(13, 13), (17, 10), (21, 9), (23, 10), (21, 13), (17, 16),
               (13, 16)], WING)
    d.line([(14, 15), (17, 14), (20, 12)], fill=TEAL)
    d.line([(18, 11), (21, 10)], fill=WHITE)
    d.point((28, 5), fill=WHITE)
    return sprite.resize((58, 43), Image.Resampling.NEAREST) if large else sprite


@lru_cache(maxsize=60)
def flying(wing, direction, compact, accent):
    sprite = Image.new("RGBA", (35, 21))
    d = ImageDraw.Draw(sprite)
    tip = (10 - abs(wing), 9 - 3 * wing)
    d.polygon([(13, 10), tip, (tip[0]+4, tip[1]+wing), (21, 9), (19, 12)],
              WING, outline=RIM)
    d.line([(14, 10), (tip[0]+2, tip[1]+wing)], WHITE, width=2)
    d.polygon([(0, 14), (12, 10), (18, 10), (17, 13), (9, 15), (3, 16)],
              BLACK, outline=RIM)
    d.line((3, 15, 11, 13), fill=TEAL)
    d.polygon([(11, 11), (16, 8), (21, 7), (23, 5), (27, 5), (29, 7),
               (31, 8), (27, 9), (25, 12), (21, 14), (15, 14)],
              BLACK, outline=RIM)
    d.polygon([(16, 11), (20, 10), (24, 10), (23, 12), (20, 13), (15, 13)],
              WHITE)
    d.point((27, 7), fill=WHITE)
    d.rectangle((28, 9, 34, 14), fill=WHITE, outline=accent)
    d.line([(28, 9), (31, 11), (34, 9)], fill=WING)
    if direction < 0:
        sprite = sprite.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return sprite.resize((24, 15), Image.Resampling.NEAREST) if compact else sprite


def stamp(image, sprite, x, y, opacity=255):
    left, top = x - sprite.width // 2, y - sprite.height // 2
    mask = sprite.getchannel("A")
    if opacity < 255:
        mask = mask.point(lambda value: value * opacity // 255)
    image.paste(sprite, (left, top), mask)
