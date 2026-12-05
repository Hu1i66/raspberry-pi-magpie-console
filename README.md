# Raspberry Pi Magpie Console

树莓派上的 Magpie 用量与实时路由面板，包含 JZ07U 管理台转发、套餐余量校正、服务监测和 320×240 ILI9341 屏幕。可以搭配 [JZ07U Wi-Fi 管理台](https://github.com/Hu1i66/jz07u-wifi-console)。本地 Magpie 用量看板也可单独使用。

## 环境和入口

- 已有 Raspberry Pi OS 或 Debian、Python 3.9 及以上、已配置的 [Magpie](https://github.com/yetone/magpie)。屏幕可选，真机型号为 Pi 3B+，使用 SPI ILI9341。
- 运行用量看板时，将 `dashboard/usage/config.example.json` 复制为同目录的 `config.json`。填入自己的 Magpie 地址、使用日志路径和调用者映射，之后运行 `python3 -B dashboard/usage/app.py`。入口默认为 `http://127.0.0.1:8765/`。
- 运行组合管理台时，将根目录 Python 程序和 `display/` 放到 `~/magpie-pi/`，将 `dashboard/` 的内容放到 `~/jz07u-dashboard/`，并按同样方式准备其 `usage/config.json`。通过 `dashboard.env.example` 创建 `dashboard.env`。手动运行时请先导出这些环境变量。之后运行 `python3 -B ~/jz07u-dashboard/serve.py`，或安装目录中提供的 systemd 用户服务。默认本机访问 `http://127.0.0.1:18772/`。
- 如需在自己的 Tailscale 网络访问，设置 `MAGPIE_DASHBOARD_BIND` 和 `MAGPIE_DASHBOARD_TRUSTED_IP`。组合管理台只接受可信来源。端口 18773 用于转发 JZ07U，18469 用于 Magpie 原生 Web。转发要求 Pi 能直接访问 JZ07U 的热点子网。服务模板的 `192.0.2.x` 是占位地址，填入实际地址后再安装。
- 原生 Magpie Web 如果启用认证，可在 `~/jz07u-dashboard/native-web.env` 放置 `MAGPIE_WEB_KEY=<自己的密钥>`，权限设为 `0600`。套餐余量校正需要按实际运营商账户完成本机授权和浏览器配置。

## SPI 屏幕

按 `display/tft_config.py` 核对 SPI 总线、片选映射和 BCM 引脚编号。启用系统 SPI，安装 `display/requirements.txt` 中的依赖与文泉驿微米黑字体，确认运行用户可访问 SPI/GPIO。执行 `python3 -B ~/magpie-pi/display/monitor.py`，或适配 `systemd/pi-display.service`。默认从 `192.168.75.1:8772` 读取 JZ07U 数据。备用风扇脚本的默认运行只预览控制值。

## Magpie 网关扩展

`patches/magpie-pi.patch` 保存了本项目对上游 v0.1.4759 的网关候补及预算扩展。将上游固定到 `patches/upstream-commit.txt` 的提交，先运行 `git apply --check`，再应用补丁。使用上游的 Go 工具链和构建流程。基础看板和显示可使用上游发行版。需要网关候补功能时，按 `patches/pi-fallback.example.json` 在本机 Magpie 数据目录创建 `pi-fallback.json`，管理自己的供应商、模型和密钥 ID。

项目代码使用 MIT。Magpie 补丁和图标保留各目录中的来源许可证。品牌标志用于在界面识别上游服务。
