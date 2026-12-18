import pathlib, re, sys
R=pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0,str(R/"app"))
from version import APP_VERSION
assert APP_VERSION==(R/"app/VERSION.txt").read_text(encoding="utf-8").strip()
assert (R/"app/VERSION.txt").read_text().strip()==APP_VERSION
main=(R/"app/main.py").read_text(encoding="utf-8")
assert "APP_VERSION" in main and 'v1.1")' not in main
go=(R/"installer-src/installer/main.go").read_text(encoding="utf-8")
assert f'const appVersion = "{APP_VERSION}"' in go
assert "runningAppProcesses" in go and "VERSION.txt" in go
assert "安装未完成" in go  # skipped -> explicit fail, never success
doc_path=R/"dist/安装说明.md"
if doc_path.exists():  # dist 为本地打包产物，未入库时跳过
    assert f"v{APP_VERSION}" in doc_path.read_text(encoding="utf-8").splitlines()[0]
# audio level + pause reason plumbing
rt=(R/"app/realtime.py").read_text(encoding="utf-8")
assert "def audio_level" in rt and "pause_reason" in rt and "self.level" in rt
ov=(R/"app/overlay.py").read_text(encoding="utf-8")
assert "def set_paused(self, paused, reason" in ov
print("test_v121 ok")
