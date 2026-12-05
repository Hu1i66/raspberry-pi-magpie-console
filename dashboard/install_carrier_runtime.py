"""Extract a signed Debian headless-browser runtime into the dashboard directory."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import shlex
import shutil
import subprocess
from urllib.parse import urlsplit, urlunsplit


ROOT = Path(__file__).resolve().parent / "carrier-runtime"
PACKAGES = ROOT / "packages"
DESTINATION = ROOT / "root"
MIRRORS = {"deb.debian.org", "security.debian.org", "archive.raspberrypi.com"}


def acquire(item):
    uri, name, size, checksum = shlex.split(item)
    url = urlsplit(uri)
    if url.hostname not in MIRRORS or not url.path.endswith(".deb") or Path(name).name != name:
        raise ValueError("Unexpected APT repository or package")
    source = urlunsplit(("https",url.netloc,url.path,url.query,""))
    algo, expected = checksum.split(":",1)
    if algo not in {"SHA256","SHA512"}:
        raise ValueError("APT manifest hash was insufficient")
    path = PACKAGES / name

    def verified(file):
        if not file.is_file() or file.stat().st_size != int(size):
            return False
        with file.open("rb") as data:
            return hashlib.file_digest(data,algo.lower()).hexdigest() == expected

    if not verified(path):
        partial = path.with_suffix(".part")
        subprocess.run(("curl","-4","--proto","=https","--fail","--silent","--show-error",
                        "--connect-timeout","8","--max-time","650","--retry","2",
                        "--limit-rate","360k","--output",str(partial),source),check=True)
        if not verified(partial):
            raise ValueError(f"Package integrity check failed for {name}")
        partial.replace(path)
    print(name,flush=True)
    return path


def main():
    PACKAGES.mkdir(parents=True,exist_ok=True)
    DESTINATION.mkdir(exist_ok=True)
    apt = ("apt-get","-s","--no-install-recommends","install",
           "chromium-headless-shell","python3-websocket","fonts-wqy-zenhei")
    plan = subprocess.check_output(apt,text=True)
    names = [line.split()[1] for line in plan.splitlines() if line.startswith("Inst ")]
    if not names:
        raise RuntimeError("APT did not provide a browser package plan")
    manifest = subprocess.check_output(("apt-get","--print-uris","download",*names),
                                       text=True,cwd=ROOT)
    items = [line for line in manifest.splitlines() if line.startswith("'")]
    if len(items) != len(names):
        raise RuntimeError("APT manifest omitted a package")
    with ThreadPoolExecutor(max_workers=3) as jobs:
        for package in jobs.map(acquire,items):
            subprocess.run(("dpkg-deb","-x",str(package),str(DESTINATION)),check=True)
    (DESTINATION/".ready").touch()
    trash = Path.home()/".local/share/Trash/files"
    trash.mkdir(parents=True,exist_ok=True)
    print("Temporary package download bytes:",sum(p.stat().st_size for p in PACKAGES.iterdir()),flush=True)
    shutil.move(str(PACKAGES),str(trash/("jz07u-carrier-debs-"+str(PACKAGES.stat().st_mtime_ns))))


if __name__ == "__main__":
    main()
