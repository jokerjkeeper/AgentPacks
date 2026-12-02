#!/usr/bin/env python3
"""Shrink verification screenshots: convert shots/*.png to JPG with a capped long edge.

Usage:
    python .agent/scripts/shrink_shots.py <verification id or dir> [--max 1280] [--quality 80]
    python .agent/scripts/shrink_shots.py --all

For each run it converts shots/*.png (and oversized *.jpg) to JPG, deletes the PNG,
and rewrites the matching paths in meta.json (cases[].shots) from .png to .jpg.
Needs Pillow; on Windows without Pillow it falls back to PowerShell System.Drawing.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path("verification")

PS_SCRIPT = r"""
param([string]$Src, [string]$Dst, [int]$Max, [int]$Quality)
Add-Type -AssemblyName System.Drawing
$img = [System.Drawing.Image]::FromFile($Src)
try {
  $scale = [Math]::Min(1.0, $Max / [Math]::Max($img.Width, $img.Height))
  $w = [int]([Math]::Round($img.Width * $scale)); $h = [int]([Math]::Round($img.Height * $scale))
  $bmp = New-Object System.Drawing.Bitmap $w, $h
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
  $g.Clear([System.Drawing.Color]::White)
  $g.DrawImage($img, 0, 0, $w, $h)
  $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $params = New-Object System.Drawing.Imaging.EncoderParameters 1
  $params.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), ([long]$Quality)
  $bmp.Save($Dst, $codec, $params)
  $g.Dispose(); $bmp.Dispose()
} finally { $img.Dispose() }
"""


def convert(src: Path, dst: Path, max_edge: int, quality: int) -> None:
    """Write src as a JPG at dst, long edge capped at max_edge; alpha is flattened onto white."""
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        Image = None
    if Image is not None:
        with Image.open(src) as img:
            img.thumbnail((max_edge, max_edge))
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                flat = Image.new("RGB", img.size, (255, 255, 255))
                flat.paste(img, mask=img.split()[-1])
                img = flat
            else:
                img = img.convert("RGB")
            img.save(dst, "JPEG", quality=quality, optimize=True)
        return
    if sys.platform != "win32":
        raise RuntimeError("需要 Pillow：pip install pillow")
    script = Path(dst.parent, "_shrink.ps1")
    script.write_text(PS_SCRIPT, encoding="utf-8")
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                        str(src.resolve()), str(dst.resolve()), str(max_edge), str(quality)], check=True)
    finally:
        script.unlink(missing_ok=True)


def shrink_run(run_dir: Path, max_edge: int, quality: int) -> int:
    """Convert one run's shots and fix meta.json; returns how many files were written."""
    shots = run_dir / "shots"
    if not shots.is_dir():
        return 0
    renamed: dict[str, str] = {}
    count = 0
    for src in sorted(shots.iterdir()):
        ext = src.suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg"):
            continue
        dst = src.with_suffix(".jpg")
        if ext != ".png":
            try:
                from PIL import Image  # type: ignore
                with Image.open(src) as img:
                    if max(img.size) <= max_edge:
                        continue
            except ImportError:
                continue
            tmp = src.with_name(src.stem + ".tmp.jpg")
            convert(src, tmp, max_edge, quality)
            tmp.replace(dst)
        else:
            convert(src, dst, max_edge, quality)
            src.unlink()
            renamed[f"shots/{src.name}"] = f"shots/{dst.name}"
        count += 1
        print(f"  {dst.relative_to(ROOT)}  {dst.stat().st_size // 1024} KB")
    meta_path = run_dir / "meta.json"
    if renamed and meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        for case in meta.get("cases", []):
            case["shots"] = [renamed.get(s, s) for s in case.get("shots", [])]
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return count


def main() -> int:
    """Parse arguments and shrink the requested runs."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", nargs="?", help="verification id（ver_...）或目錄")
    parser.add_argument("--all", action="store_true", help="處理 verification/ 下所有驗收")
    parser.add_argument("--max", type=int, default=1280, help="長邊上限（px），預設 1280")
    parser.add_argument("--quality", type=int, default=80, help="JPG 品質，預設 80")
    args = parser.parse_args()
    if args.all:
        runs = sorted(p for p in ROOT.glob("ver_*") if p.is_dir())
    elif args.run:
        run = Path(args.run)
        runs = [run if run.is_dir() else ROOT / args.run]
    else:
        parser.error("給一個驗收 id，或用 --all")
    total = 0
    for run in runs:
        if not run.is_dir():
            print(f"找不到 {run}", file=sys.stderr)
            return 1
        try:
            total += shrink_run(run, args.max, args.quality)
        except (OSError, RuntimeError, subprocess.CalledProcessError) as err:
            print(f"{run.name} 轉檔失敗：{err}", file=sys.stderr)
            return 1
    print(f"完成：{total} 張")
    return 0


if __name__ == "__main__":
    sys.exit(main())
