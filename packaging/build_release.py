"""Build one versioned Windows single-file release into the shared output folder."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from release_version import ROOT, metadata, resolve_version


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def run_logged(command, log):
    print("Building:", log.name, flush=True)
    with log.open("wb") as output:
        result = subprocess.run(list(map(str, command)), stdout=output, stderr=subprocess.STDOUT)
    if result.returncode:
        print(log.read_text(encoding="utf-8", errors="replace")[-10000:], flush=True)
        raise RuntimeError(f"Build failed ({result.returncode}); see {log}")


def windows_smoke(executable, work, docs, version):
    home = work / "windows-smoke"
    for name in ("Roaming", "Local", "tmp"):
        (home / name).mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, APPDATA=str(home / "Roaming"), LOCALAPPDATA=str(home / "Local"),
               JM_PACKAGE_SMOKE_TEST="1",
               JM_PACKAGE_SMOKE_REPORT=str(home / "result.json"),
               JM_PACKAGE_SMOKE_SCREENSHOT=str(docs / f"Windows_{version}.png"))
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    reports = []
    for restart in (False, True):
        # The restart also checks that the bootloader tolerates invalid TEMP/TMP.
        env["TEMP"] = env["TMP"] = str(home / ("missing-temp" if restart else "tmp"))
        env["JM_PACKAGE_SMOKE_RESTART"] = "1" if restart else "0"
        result_path = home / "result.json"
        result_path.unlink(missing_ok=True)
        result = subprocess.run([str(executable)], env=env, cwd=home, timeout=120,
                                startupinfo=startup)
        if not result_path.is_file():
            raise RuntimeError(f"Windows executable did not write a smoke report: exit={result.returncode}")
        report = json.loads(result_path.read_text(encoding="utf-8"))
        if result.returncode or report["result"] != "passed" or report["version"] != version:
            raise RuntimeError(f"Windows package smoke failed: {report}")
        if Path(report["extraction_base"]) != home / "Local" / "JMStudio" / "Runtime":
            raise RuntimeError(f"Windows package extracted outside its runtime directory: {report}")
        if report["can"]["backend"] != "pcan" or not report["can"].get("pcan_dll_loaded"):
            raise RuntimeError(f"Frozen PCAN backend is unavailable: {report}")
        reports.append(report)
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-version", help="Resume a failed build without allocating another version")
    parser.add_argument("--output-dir", default="",
                        help="Shared output directory; default dist/windows")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Run build_release.ps1 on Windows")
    if not Path(os.environ["WINDIR"], "System32/PCANBasic.dll").is_file():
        parser.error("64-bit PCANBasic.dll is required")
    version = resolve_version(args.release_version)
    app = metadata()
    exe_name = f"{app['slug']}_{version}_Windows-x64.exe"
    output = (Path(args.output_dir) if args.output_dir else ROOT / "dist/windows").resolve()
    output.mkdir(parents=True, exist_ok=True)
    executable = output / exe_name
    if executable.exists():
        raise RuntimeError(f"Release already exists; refusing to overwrite {executable}")
    day = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    docs = ROOT.parents[2] / ".doc/系统设计" / f"Windows发布_{day}"
    docs.mkdir(parents=True, exist_ok=True)
    build_root = ROOT / "build"
    build_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="windows-release-", dir=build_root) as temporary:
        work = Path(temporary).resolve()
        if not work.is_relative_to(build_root.resolve()):
            raise RuntimeError("Release work directory escaped the workspace")
        run_logged(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    ROOT / "packaging/build_exe.ps1", "-Python", sys.executable, "-OneFile",
                    "-SkipInstall", "-Clean", "-ReleaseVersion", version,
                    "-OutputDir", output], docs / f"Windows_{version}.log")
        if not executable.is_file():
            raise RuntimeError(f"Build output missing: {executable}")
        import pefile
        pe = pefile.PE(str(executable))
        fixed = pe.VS_FIXEDFILEINFO[0]
        file_version = (fixed.FileVersionMS >> 16, fixed.FileVersionMS & 0xffff,
                        fixed.FileVersionLS >> 16, fixed.FileVersionLS & 0xffff)
        pe.close()
        if file_version[:3] != tuple(map(int, version.split("."))):
            raise RuntimeError(f"Windows file version differs: {file_version}")
        win_reports = windows_smoke(executable, work, docs, version)
        digest = sha256(executable)
        manifest = {"software": app["name"], "version": version, "can_enabled": True,
                    "platform": "Windows-x64", "can_backend": "pcan",
                    "windows_file_version": ".".join(map(str, file_version)),
                    "artifact": {"file": exe_name, "bytes": executable.stat().st_size,
                                 "sha256": digest},
                    "windows_verification": win_reports}
        (docs / f"{exe_name}.release.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (docs / f"{exe_name}.sha256").write_text(f"{digest}  {exe_name}\n", encoding="ascii")
    if metadata()["version"] != version:
        raise RuntimeError("Source version changed during the build")
    print(f"\nRelease version: {version}\nRelease executable: {executable}", flush=True)


if __name__ == "__main__":
    main()
