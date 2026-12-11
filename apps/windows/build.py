"""Build a portable x64 archive from this checkout's shared web resources."""
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import os
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WEB = ROOT / "apps/mac/Sources/FleetApp/Resources/web"


class ClientAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.names = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        name = values.get("src") if tag == "script" else values.get("href") if tag == "link" else None
        if name:
            if Path(name).name != name:
                raise ValueError(f"Review the new resource path: {name}")
            self.names.add(name)


def stage_web(out):
    out.mkdir()
    html = (WEB / "client.html").read_text(encoding="utf-8")
    assets = ClientAssets()
    assets.feed(html)
    for name in assets.names:
        shutil.copyfile(WEB / name, out / name)
    for name in ("bridge.js", "window.css", "host.html", "host.js"):
        shutil.copyfile(HERE / name, out / name)
    if html.count("</head>") != 1:
        raise ValueError("Missing client head")
    html = html.replace("<title>舰队客户端</title>", "<title>Starfix</title>")
    command = html.replace("</head>", '<style>#importFleetBtn,#newCaptainBtn,#teamLine,#usageCluster,#memberSwitchSep{display:none!important}.rail-foot>a{font:inherit;color:inherit;padding:5px}</style><script src="window-auth.js"></script><script src="commander.js"></script></head>')
    (out / "commander.html").write_text(command, encoding="utf-8")
    for name in ("commander.js", "window-auth.js"):
        shutil.copyfile(HERE / name, out / name)
    html = html.replace("</head>", '<link rel="stylesheet" href="window.css">\n<script src="bridge.js"></script>\n</head>')
    (out / "client.html").write_text(html, encoding="utf-8")


def stage_runtime(stage):
    runtime = stage / "scripts"
    for relative in ("fleet-board", "lib", "sessions", "usage", "tmux"):
        shutil.copytree(
            ROOT / "scripts" / relative, runtime / relative,
            ignore=shutil.ignore_patterns("test_*", "*_test.py", "__pycache__", "tests", "demo"),
        )
    for name in ("send-to-tmux.sh", "send-to-session.sh", "fleet_session_sources.py", "remote-board.py", "fleet-peer.py",
                 "fleet_roster.py", "fleet-matter.py"):
        shutil.copy2(ROOT / "scripts" / name, runtime / name)


def build():
    build_dir = HERE / "build"
    build_dir.mkdir(exist_ok=True)
    env = dict(os.environ, CGO_ENABLED="0", GOOS="windows", GOARCH="amd64", GOTOOLCHAIN="local")
    with TemporaryDirectory(dir=build_dir) as tmp:
        stage = Path(tmp) / "Fleet"
        stage.mkdir()
        stage_web(stage / "web")
        subprocess.run(["go", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid=",
                        "-o", str(stage / "Starfix.exe"), "."], cwd=HERE, env=env, check=True)
        goroot = Path(subprocess.check_output(["go", "env", "GOROOT"], env=env, text=True).strip())
        shutil.copyfile(ROOT / "LICENSE", stage / "LICENSE.txt")
        notices = stage / "licenses"
        notices.mkdir()
        for name, directory in [("go", goroot)] + [
                (p.name, p) for p in sorted((goroot / "src/vendor/golang.org/x").iterdir())]:
            for filename in ("LICENSE", "PATENTS"):
                source = directory / filename
                if source.is_file():
                    shutil.copyfile(source, notices / f"{name}-{filename}.txt")
        shutil.copyfile(HERE / "README.md", stage / "README.md")
        shutil.copyfile(HERE / "setup.html", stage / "开通说明.html")
        for source, name in [("start-host.cmd", "启动主机.cmd"), ("open-pane.cmd", "打开舰员终端.cmd"), ("join.cmd", "join.cmd")]:
            data = (HERE / source).read_text(encoding="ascii")
            (stage / name).write_bytes(data.replace("\n", "\r\n").encode("ascii"))
        for name in ("commander.py", "remotes.py", "local_fleet.py"):
            shutil.copyfile(HERE / name, stage / name)
        stage_runtime(stage)
        archive = Path(tmp) / "Starfix-windows-x64.zip"
        with ZipFile(archive, "w") as bundle:
            for entry in sorted(p for p in stage.rglob("*") if p.is_file()):
                info = ZipInfo(entry.relative_to(stage.parent).as_posix())
                bundle.writestr(info, entry.read_bytes(), compress_type=ZIP_DEFLATED)
        archive.replace(build_dir / archive.name)
        print(build_dir / archive.name)


if __name__ == "__main__":
    build()
