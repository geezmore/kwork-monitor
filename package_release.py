#!/usr/bin/env python3
"""Сборка продаваемого релиза: ZIP без секретов продавца и данных покупателя.

Использование: python package_release.py [--version 1.0.0]
Результат: dist/kwork-monitor-<version>.zip
В архив НЕ попадают: .env, license.key, data/, logs/, __pycache__/, .git/,
vendor/ed25519_private.pem и любые *.key/, dist/ (прежние релизы).
"""
from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
EXCLUDE_DIRS = {".git", "__pycache__", "data", "logs", "dist", ".venv", "venv", "vendor", "_archive_license_system"}
EXCLUDE_FILES = {".env", "license.key", "ed25519_private.pem"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".zip", ".key"}


def should_include(path: Path) -> bool:
    parts = path.relative_to(BASE).parts
    if any(part in EXCLUDE_DIRS for part in parts):
        return False
    if path.name in EXCLUDE_FILES:
        return False
    if path.suffix in EXCLUDE_SUFFIXES:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Собрать релизный ZIP Kwork Monitor.")
    parser.add_argument("--version", default="1.0.0")
    args = parser.parse_args(argv)

    dist = BASE / "dist"
    dist.mkdir(exist_ok=True)
    archive = dist / f"kwork-monitor-{args.version}.zip"
    files = sorted(p for p in BASE.rglob("*") if p.is_file() and should_include(p))
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            zf.write(path, arcname=f"kwork-monitor-{args.version}/{path.relative_to(BASE)}")
    print(f"Release: {archive} ({archive.stat().st_size} bytes, {len(files)} files)")
    for path in files:
        print("  " + str(path.relative_to(BASE)))
    # контроль: приватный ключ не должен попасть в архив
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
    leaks = [n for n in names if "ed25519_private" in n or n.endswith("/.env") or n.endswith("license.key")]
    if leaks:
        print("ERROR: в релиз попали запрещённые файлы:", leaks)
        return 1
    print("OK: секретов продавца в архиве нет")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
