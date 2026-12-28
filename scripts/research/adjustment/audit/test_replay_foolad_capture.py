from __future__ import annotations

import importlib.util
import io
import tarfile
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("replay_foolad_capture.py")
SPEC = importlib.util.spec_from_file_location("foolad_offline_replay", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def make_tar(path: Path, members: list[tuple[str, bytes]]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in members:
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return path


def test_safe_extract_tar_accepts_regular_files(tmp_path: Path) -> None:
    archive = make_tar(tmp_path / "capture.tar.gz", [
        ("capture/tsetmc-capture/acquisition_manifest.json", b'{"status":"COMPLETE"}'),
        ("capture/foolad/identity.json", b'{"ticker":"foolad"}'),
    ])
    destination = tmp_path / "extract"
    MODULE.safe_extract_tar(archive, destination)
    assert (destination / "capture/tsetmc-capture/acquisition_manifest.json").read_text() == '{"status":"COMPLETE"}'
    assert (destination / "capture/foolad/identity.json").is_file()


def test_safe_extract_tar_rejects_path_traversal(tmp_path: Path) -> None:
    archive = make_tar(tmp_path / "unsafe.tar.gz", [("../outside.txt", b"nope")])
    try:
        MODULE.safe_extract_tar(archive, tmp_path / "extract")
    except ValueError as exc:
        assert "unsafe archive member path" in str(exc)
    else:
        raise AssertionError("path traversal archive must be rejected")


def test_safe_extract_tar_rejects_symlink_entries(tmp_path: Path) -> None:
    archive_path = tmp_path / "link.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        info = tarfile.TarInfo("capture/link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../../outside"
        archive.addfile(info)
    try:
        MODULE.safe_extract_tar(archive_path, tmp_path / "extract")
    except ValueError as exc:
        assert "unsupported archive entry type" in str(exc)
    else:
        raise AssertionError("symlink archive entry must be rejected")


def test_locate_capture_root_finds_retained_replay_layout(tmp_path: Path) -> None:
    capture = tmp_path / "run"
    (capture / "tsetmc-capture/raw/tsetmc").mkdir(parents=True)
    (capture / "tsetmc-capture/acquisition_manifest.json").write_text("{}", encoding="utf-8")
    (capture / "foolad").mkdir()
    (capture / "foolad/identity.json").write_text("{}", encoding="utf-8")
    found_capture, found_symbol = MODULE.locate_capture_root(tmp_path)
    assert found_capture == capture / "tsetmc-capture"
    assert found_symbol == capture / "foolad"


def test_locate_capture_root_rejects_incomplete_layout(tmp_path: Path) -> None:
    try:
        MODULE.locate_capture_root(tmp_path)
    except FileNotFoundError as exc:
        assert "capture layout not found" in str(exc)
    else:
        raise AssertionError("incomplete replay layout must be rejected")
