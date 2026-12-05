"""屏幕参数集中配置。接线变了只改这个文件。

注意 luma.lcd 的 ili9341 驱动只接受 width=320 / height=240 这一组配置
（源码里 supported 列表只有 320x240、240x240、320x180），
竖屏是靠 rotate=1 或 3 旋转出来的，别把 width/height 反过来填。
"""

# ---- 树莓派 GPIO（BCM 编号，不是物理引脚号）----
GPIO_DC = 17      # 物理 pin 11
GPIO_RST = 26     # 物理 pin 37

# ---- SPI ----
SPI_PORT = 0
SPI_DEVICE = 0            # CE0 经 spi0-1cs 映射至 GPIO22（物理 pin 15）
# 只允许 0.5/1/2/4/8/16/20/24/28/32/36/40/44/48/50/52 MHz，写别的会断言失败
BUS_SPEED_HZ = 32000000

# ---- 屏幕方向 ----
# 驱动固定按 320x240 配置
DRIVER_WIDTH = 320
DRIVER_HEIGHT = 240
# 1 或 3 -> 竖屏 240x320（本屏的物理方向）
# 0 或 2 -> 横屏 320x240
# 原竖屏为 3，顺时针再转 90° 对应 luma 的 0。
ROTATE = 0

# ---- 字体 ----
# 中文必须用带中文字形的字体，DejaVu 没有汉字会显示成方块
FONT_CN = "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"
FONT_EN = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
