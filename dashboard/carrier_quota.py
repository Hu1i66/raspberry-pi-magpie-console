"""Read the authenticated 10086 quota page from the Pi's own browser profile."""

import argparse
import base64
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


PORTAL = "https://shop.10086.cn/i/?f=packremainqry"
BOARD = "http://192.168.75.1:8772"
BEIJING = timezone(timedelta(hours=8))
STATE = Path.home() / ".local/state/jz07u-carrier"
PROFILE = STATE / "profile"
RUNTIME = Path(__file__).resolve().parent / "carrier-runtime/root"
QR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "jz07u-carrier-qr.png"
REFRESH = STATE / "refresh"
KEEPALIVE_SECONDS = 3600
READ_PAGE = """(() => ({
    url: location.href,
    account: document.getElementById('loginStr')?.innerText.trim(),
    observed: document.getElementById('remain-time')?.innerText.trim(),
    groups: [...document.querySelectorAll('#mealInfo table')].map(
        table => [...table.rows].map(row => row.innerText.trim()))
}))()"""
READ_QR = """(() => {
    if (location.hostname !== 'login.10086.cn') return null;
    if ([...document.querySelectorAll('button')].some(b =>
        b.getClientRects().length && b.innerText.trim() === '请点击刷新')) return {expired:true};
    const img = document.getElementById('qrcodeimg');
    if (!img?.naturalWidth || !img.getClientRects().length) return null;
    const {x,y,width,height} = img.getBoundingClientRect();
    return width >= 80 && height >= 80 ? {x,y,width,height,scale:1} : null;
})()"""
DOMESTIC = re.compile(r"(?:(?:全国|国内)通用(?:上网)?流量|国内流量)")
EXCLUDED = re.compile(r"定向|闲时|夜间|省内|专用|境外|港澳台|国际")
REMAINING = re.compile(r"剩余\s*([0-9]+(?:\.[0-9]{1,3})?)\s*(GB|MB|KB|B)(?![a-z])", re.I)
ACCOUNT = re.compile(r"\d{2}\*{6}\d{3}")
DIVISOR = {"GB": 1, "MB": 1024, "KB": 1024**2, "B": 1024**3}


class LoginRequired(RuntimeError):
    pass


class QuotaUnavailable(RuntimeError):
    pass


class BrowserConnectionLost(QuotaUnavailable):
    pass


def parse_reading(page, now):
    url = urlsplit(page["url"])
    if url.hostname == "login.10086.cn":
        raise LoginRequired("中国移动登录已失效或尚未登录")
    if (url.scheme, url.hostname, url.path) != ("https", "shop.10086.cn", "/i/") or (
            parse_qs(url.query).get("f") != ["packremainqry"]):
        raise QuotaUnavailable("官网跳转到非余量页面")
    account = page.get("account") or ""
    if not ACCOUNT.fullmatch(account):
        raise QuotaUnavailable("官网尚未显示已登录号码")
    try:
        observed = datetime.strptime(page.get("observed") or "", "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING)
    except ValueError as error:
        raise QuotaUnavailable("官网尚未显示查询时间") from error
    if not -30 <= (now-observed).total_seconds() <= 600:
        raise QuotaUnavailable("官网数据时间过旧或与设备时间不一致")

    total = shared = Decimal(0)
    matched = 0
    for group in page.get("groups", []):
        if not group or not DOMESTIC.search(group[0]) or EXCLUDED.search(group[0]):
            continue
        for resource, balance in zip(group[1::2], group[2::2]):
            if "流量" not in resource or EXCLUDED.search(resource):
                continue
            match = REMAINING.search(balance)
            if not match:
                raise QuotaUnavailable("官网通用流量列表不完整")
            amount = Decimal(match[1])/DIVISOR[match[2].upper()]
            total += amount
            if "共享" in resource:
                shared += amount
            matched += 1
    if not matched:
        raise QuotaUnavailable("官网暂无可核对的国内通用流量项")
    return {"gb":float(total), "shared_gb":float(shared), "account":account,
            "observed_at":observed.isoformat()}


def write_status(result, **fields):
    path = STATE / "status.json"
    old = {}
    with contextlib.suppress(FileNotFoundError, json.JSONDecodeError):
        old = json.loads(path.read_text())
    body = {"status":result, "checked_at":datetime.now(BEIJING).isoformat(timespec="seconds"),
            "last_success":old.get("last_success"), **fields}
    stage = STATE / "status.new"
    stage.write_text(json.dumps(body,ensure_ascii=False))
    stage.replace(path)


class Browser:
    def __init__(self, opener):
        self.opener = opener
        self.process = None
        self.ws = None
        self.counter = 0
        self.reloaded_at = 0
        self.connection_errors = (OSError,)

    def __enter__(self):
        lib = RUNTIME / "usr/lib"
        browser = next((p for p in lib.glob("chromium*/**/*headless-shell")
                        if p.is_file() and os.access(p,os.X_OK)),None)
        if browser is None:
            raise QuotaUnavailable("树莓派查询浏览器尚未就绪")
        try:
            from websocket import WebSocketException, create_connection
        except ImportError as error:
            raise QuotaUnavailable("树莓派查询组件尚未就绪") from error
        self.connection_errors = (OSError,WebSocketException)
        arch_lib = lib/"aarch64-linux-gnu"
        env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join((str(arch_lib),str(arch_lib/"pulseaudio"))),
                   FONTCONFIG_FILE=str(RUNTIME/"etc/fonts/fonts.conf"))
        self.start = time.time()
        self.process = subprocess.Popen([str(browser), f"--user-data-dir={PROFILE}",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
            "--restore-last-session", "--no-first-run", "--no-proxy-server", "--disable-gpu", "--renderer-process-limit=2",
            "--window-size=1100,760", PORTAL],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        try:
            active = PROFILE / "DevToolsActivePort"
            for _ in range(32):
                if self.process.poll() is not None:
                    raise QuotaUnavailable("树莓派查询浏览器启动失败")
                if active.is_file() and active.stat().st_mtime >= self.start:
                    self.port = int(active.read_text().splitlines()[0])
                    page = None
                    with contextlib.suppress(OSError):
                        with self.opener.open(f"http://127.0.0.1:{self.port}/json/list",timeout=3) as response:
                            page = next((p for p in json.load(response) if p.get("type")=="page"),None)
                    if page:
                        self.ws = create_connection(page["webSocketDebuggerUrl"],timeout=6,suppress_origin=True)
                        self.send("Page.navigate",{"url":PORTAL})
                        return self
                time.sleep(.5)
            raise QuotaUnavailable("树莓派查询浏览器没有就绪")
        except BaseException:
            self.__exit__(None,None,None)
            raise

    def __exit__(self, *_):
        if self.ws:
            with contextlib.suppress(*self.connection_errors):
                self.counter += 1
                self.ws.send(json.dumps({"id":self.counter,"method":"Browser.close"}))
                self.ws.close()
        if self.process and self.process.poll() is None:
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.process.wait(timeout=3)

    def send(self,method,params):
        self.counter += 1
        try:
            self.ws.send(json.dumps({"id":self.counter,"method":method,"params":params}))
            while True:
                result=json.loads(self.ws.recv())
                if result.get("id") == self.counter:
                    if "error" in result:
                        raise QuotaUnavailable("官网浏览器会话交互失败")
                    return result["result"]
        except self.connection_errors as error:
            raise BrowserConnectionLost("浏览器连接已中断") from error

    def read(self, wait_for_login, after=None):
        deadline=time.monotonic()+(420 if wait_for_login else 47)
        if wait_for_login:
            print(f"Chrome DevTools loopback port: {self.port}",flush=True)
        next_qr=0
        refreshed_after_login=False
        while True:
            page=self.send("Runtime.evaluate",{"expression":READ_PAGE,"returnByValue":True})["result"].get("value",{})
            try:
                reading=parse_reading(page,datetime.now(BEIJING))
                if after and reading["observed_at"]<=after:
                    raise QuotaUnavailable("官网尚未返回新的查询时间")
                return reading
            except LoginRequired:
                if not wait_for_login or time.monotonic()>=deadline:
                    raise
                refreshed_after_login=False
                if time.monotonic()>=next_qr:
                    self.publish_qr()
                    next_qr=time.monotonic()+3
            except (QuotaUnavailable, KeyError) as error:
                if time.monotonic()>=deadline:
                    if isinstance(error,KeyError):
                        raise QuotaUnavailable("官网页面未准备好") from error
                    raise
                # The login redirect can render the previous query from the browser profile.
                if (wait_for_login and not refreshed_after_login and page.get("observed")
                        and ACCOUNT.fullmatch(page.get("account") or "")
                        and urlsplit(page.get("url","")).hostname=="shop.10086.cn"):
                    refreshed_after_login=True
                    self.send("Page.reload",{"ignoreCache":True})
            time.sleep(1)

    def publish_qr(self):
        response=self.send("Runtime.evaluate",{"expression":READ_QR,"returnByValue":True})
        clip=response["result"].get("value")
        if clip and clip.get("expired"):
            QR.unlink(missing_ok=True)
            if time.monotonic()-self.reloaded_at>=35:
                self.send("Page.navigate",{"url":PORTAL})
                self.reloaded_at=time.monotonic()
            return
        if clip:
            image=self.send("Page.captureScreenshot",{"format":"png","clip":clip})["data"]
            stage=QR.with_suffix(".new")
            stage.write_bytes(base64.b64decode(image))
            stage.replace(QR)


def save_reading(reading, opener):
    request=Request(BOARD+"/api/sim-quota/website",data=json.dumps(reading).encode(),
                    headers={"Origin":BOARD,"Content-Type":"application/json"})
    try:
        with opener.open(request,timeout=7) as response:
            if not json.load(response).get("ok"):
                raise QuotaUnavailable("管理台没有保存官网余量")
    except HTTPError as error:
        reason=""
        with contextlib.suppress(OSError,ValueError,AttributeError):
            reason=json.loads(error.read(2048)).get("error","")
        if reason == "管理台已有同时间或更新的余量":
            raise QuotaUnavailable(reason) from error
        raise QuotaUnavailable(f"管理台拒绝官网校正（HTTP {error.code}）") from error
    write_status("synced",last_success=reading["observed_at"])
    print("官网余量已同步",flush=True)


def keep_session(browser, opener, last_observed):
    next_check=time.monotonic()+KEEPALIVE_SECONDS
    while True:
        with contextlib.suppress(QuotaUnavailable):
            browser.send("Page.setWebLifecycleState",{"state":"frozen"})
        while not REFRESH.exists() and time.monotonic()<next_check:
            time.sleep(2)
        requested=REFRESH.exists()
        write_status("running")
        REFRESH.unlink(missing_ok=True)
        try:
            with contextlib.suppress(QuotaUnavailable):
                browser.send("Page.setWebLifecycleState",{"state":"active"})
            browser.send("Page.reload",{"ignoreCache":True})
            reading=browser.read(False,after=last_observed)
            last_observed=reading["observed_at"]
            if requested:
                save_reading(reading,opener)
            else:
                write_status("synced")
        except (LoginRequired,BrowserConnectionLost):
            raise
        except (QuotaUnavailable,OSError,ValueError,KeyError) as error:
            if browser.process.poll() is not None:
                raise
            write_status("unavailable",detail=str(error) if isinstance(error,QuotaUnavailable)
                         else f"查询暂遇到 {type(error).__name__}，会话仍在等待下次查询")
        next_check=time.monotonic()+KEEPALIVE_SECONDS


def request_refresh():
    REFRESH.touch()
    for _ in range(58):
        try:
            record=json.loads((STATE/"status.json").read_text())
        except (OSError,ValueError):
            time.sleep(1)
            continue
        if not REFRESH.exists() and record.get("status") not in {"authorizing","running"}:
            return 0 if record.get("status")=="synced" else 2 if record.get("status")=="login_required" else 1
        time.sleep(1)
    REFRESH.unlink(missing_ok=True)
    return 1


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize",action="store_true",help="allow time for normal interactive login")
    options=parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(parents=True,exist_ok=True)
    opener=build_opener(ProxyHandler({}))
    with (STATE/"lock").open("a") as guard:
        try:
            fcntl.flock(guard,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 1 if options.authorize else request_refresh()
        try:
            write_status("authorizing" if options.authorize else "running")
            started=(datetime.now(BEIJING)-timedelta(seconds=3)).isoformat(timespec="seconds")
            with Browser(opener) as browser:
                reading=browser.read(options.authorize,after=started)
                REFRESH.unlink(missing_ok=True)
                if options.authorize:
                    QR.unlink(missing_ok=True)
                    try:
                        save_reading(reading,opener)
                    except (QuotaUnavailable,OSError,ValueError,KeyError) as error:
                        write_status("unavailable",detail=str(error) if isinstance(error,QuotaUnavailable)
                                     else f"首次校正遇到 {type(error).__name__}，已保留官网会话")
                    keep_session(browser,opener,reading["observed_at"])
                else:
                    save_reading(reading,opener)
        except LoginRequired as error:
            write_status("login_required",detail=str(error))
            return 2
        except (QuotaUnavailable,OSError,ValueError,KeyError) as error:
            write_status("unavailable",detail=str(error) if isinstance(error,QuotaUnavailable)
                         else f"官网或管理台暂不可读（{type(error).__name__}）")
            return 1
        finally:
            if options.authorize:
                QR.unlink(missing_ok=True)
                REFRESH.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
