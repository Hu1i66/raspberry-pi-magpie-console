"""设备初始化封装，三个脚本共用。"""
import os

from luma.core.interface.serial import spi
from luma.lcd.device import ili9341
from PIL import ImageFont

import tft_config as cfg


def make_device():
    """建立 ILI9341 设备。竖屏/横屏由 cfg.ROTATE 决定，

    设备实际可用尺寸用 dev.size 取（rotate 为奇数时宽高会交换）。
    """
    serial = spi(
        port=cfg.SPI_PORT,
        device=cfg.SPI_DEVICE,
        bus_speed_hz=cfg.BUS_SPEED_HZ,
        gpio_DC=cfg.GPIO_DC,
        gpio_RST=cfg.GPIO_RST,
    )
    return ili9341(
        serial,
        width=cfg.DRIVER_WIDTH,
        height=cfg.DRIVER_HEIGHT,
        rotate=cfg.ROTATE,
    )


def load_font(size):
    """优先用中文字体，没有则退到 DejaVu，再没有就用内置点阵。"""
    for path in (cfg.FONT_CN, cfg.FONT_EN):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()
