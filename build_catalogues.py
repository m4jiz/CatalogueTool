#!/usr/bin/env python3
"""
Catalogue PDF Tier Builder — Strict MozJPEG Edition (macOS & Windows).

STRICT CONSISTENCY POLICY:
  - Uses ONLY genuine MozJPEG (cjpeg / cjpeg-static) + Lanczos resampling.
  - NEVER falls back to Pillow JPEG, plain libjpeg, or relaxed PDF save modes.
  - LQ quality floor is locked at 96 DPI / Q65 (refuses to produce muddy sub-96 DPI output).
  - Always completes MQ and HQ first; if LQ cannot fit under the cap at >= 96 DPI,
    MQ and HQ remain intact, oversized LQ is deleted, and the script exits with code 1.

Output structure (one folder per input master PDF):
    output/<Catalogue Name>/
        <Catalogue Name> - YYYY-MM-DD - LQ.pdf   (<= 18.0 MB cap for Email / WhatsApp)
        <Catalogue Name> - YYYY-MM-DD - MQ.pdf   (150 DPI Crisp MozJPEG Q78 for B2B sending)
        <Catalogue Name> - YYYY-MM-DD - HQ.pdf   (100% untouched RAW master for Google Drive)

Usage:
    python build_catalogue_tiers.py ./masters
    python build_catalogue_tiers.py "Dayan Collection - EN.pdf"
    python build_catalogue_tiers.py ./masters --max-lq-mb 14.0
    python build_catalogue_tiers.py ./masters --skip-existing
"""

import argparse
import csv
import io
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageCms, ImageFilter

# Ensure Persian/Arabic/Unicode filenames print cleanly on Windows consoles
for _stream_name in ("stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# Silence noisy MuPDF stderr logs on repaired Canva PDFs
if hasattr(pymupdf, "TOOLS"):
    if hasattr(pymupdf.TOOLS, "mupdf_display_errors"):
        pymupdf.TOOLS.mupdf_display_errors(False)
    if hasattr(pymupdf.TOOLS, "mupdf_display_warnings"):
        pymupdf.TOOLS.mupdf_display_warnings(False)

A4_LONG_IN = 297.0 / 25.4        # 11.693 in
OVERSIZED_LONG_EDGE_IN = 13.0    # Pages longer than 13 in (~330 mm) trigger A4 scaling

# Verified 64-bit Windows MozJPEG 4.1.5 static build (Scoop Main bucket)
WIN_MOZJPEG_URLS = [
    "https://github.com/garyzyg/mozjpeg-windows/releases/download/4.1.5/mozjpeg-x64.zip",
]

# MQ (Medium Quality): Fixed 150 DPI Crisp MozJPEG profile
MQ_PROFILE = {
    "name": "crisp_150_q78",
    "dpi": 150,
    "quality": 78,
    "chroma": "2x2",
    "usm": (0.8, 45, 2),
}

# LQ (Low Quality / QuickSend): Adaptive MozJPEG ladder with 96 DPI / Q65 quality floor
LQ_LADDER = [
    {"name": "150dpi_q70_mild", "dpi": 150, "quality": 70, "chroma": "2x2", "usm": (0.7, 20, 2), "est_kb_pg": 270},
    {"name": "135dpi_q72",      "dpi": 135, "quality": 72, "chroma": "2x2", "usm": (0.8, 35, 2), "est_kb_pg": 230},
    {"name": "120dpi_q72",      "dpi": 120, "quality": 72, "chroma": "2x2", "usm": (0.8, 40, 2), "est_kb_pg": 195},
    {"name": "108dpi_q68",      "dpi": 108, "quality": 68, "chroma": "2x2", "usm": (0.7, 30, 2), "est_kb_pg": 150},
    {"name": "96dpi_q65",       "dpi": 96,  "quality": 65, "chroma": "2x2", "usm": (0.7, 25, 2), "est_kb_pg": 120},
]

_SRGB_PROFILE = ImageCms.createProfile("sRGB")


# ---------------------------------------------------------------------------
# Strict MozJPEG Discovery & Verification (Zero Fallbacks)
# ---------------------------------------------------------------------------

def _verify_mozjpeg_binary(path: Path) -> bool:
    """
    Strictly verify that `path` is a genuine, working MozJPEG cjpeg binary
    (rejects plain libjpeg/libjpeg-turbo to guarantee identical trellis output).
    """
    if not path or not path.is_file():
        return False
    try:
        help_res = subprocess.run([str(path), "-help"], capture_output=True, timeout=5)
        help_text = (help_res.stdout + help_res.stderr).lower()

        is_mozjpeg = (b"-quant-table" in help_text) or (b"-notrellis" in help_text)
        has_baseline = b"-baseline" in help_text
        if not (is_mozjpeg and has_baseline):
            return False

        tiny = Image.new("RGB", (16, 16), (180, 140, 100))
        ppm_buf = io.BytesIO()
        tiny.save(ppm_buf, format="PPM")
        proc = subprocess.run(
            [str(path), "-quality", "75", "-optimize", "-baseline", "-sample", "2x2"],
            input=ppm_buf.getvalue(),
            capture_output=True,
            timeout=10,
        )
        return proc.returncode == 0 and proc.stdout.startswith(b"\xff\xd8")
    except Exception:
        return False


def _download_windows_mozjpeg(target_dir: Path) -> Path:
    """Fallback auto-download into tools/win/ if cjpeg-static.exe wasn't bundled in the zip."""
    if platform.system() != "Windows":
        raise RuntimeError("Auto-download is only available on 64-bit Windows.")
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise RuntimeError(f"Unsupported Windows architecture for auto-download: {platform.machine()}")

    target_dir.mkdir(parents=True, exist_ok=True)
    print("MozJPEG not bundled in tools/win/ — downloading Windows MozJPEG 4.1.5...", flush=True)

    errors = []
    for url in WIN_MOZJPEG_URLS:
        zip_path = target_dir / "mozjpeg_download.zip"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "CatalogueTool/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp, zip_path.open("wb") as f:
                shutil.copyfileobj(resp, f)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(target_dir)
            zip_path.unlink(missing_ok=True)

            for name in ("cjpeg-static.exe", "cjpeg.exe"):
                for found in target_dir.rglob(name):
                    if _verify_mozjpeg_binary(found):
                        print(f"   Verified MozJPEG binary: {found}", flush=True)
                        return found
            errors.append(f"{url}: archive contained no valid MozJPEG binary")
        except Exception as e:
            zip_path.unlink(missing_ok=True)
            errors.append(f"{url}: {e}")

    raise RuntimeError(
        "STRICT MODE ERROR: MozJPEG not found in tools/win/ and download failed.\n"
        + "\n".join(f"  - {err}" for err in errors)
        + "\nPlace cjpeg-static.exe inside tools/win/ (or check internet/VPN) and retry."
    )


class StrictMozJpegEncoder:
    """Strict MozJPEG-only encoder. Raises an error instead of ever falling back."""

    def __init__(self, script_dir: Path, allow_download: bool = True):
        win_tools_dir = script_dir / "tools" / "win"
        is_windows = platform.system() == "Windows"

        candidates = []
        if is_windows:
            candidates.extend([
                win_tools_dir / "cjpeg-static.exe",
                win_tools_dir / "cjpeg.exe",
                script_dir / "tools" / "cjpeg-static.exe",
                script_dir / "tools" / "cjpeg.exe",
                script_dir / ".tools" / "mozjpeg" / "cjpeg-static.exe",
                script_dir / ".tools" / "mozjpeg" / "cjpeg.exe",
                Path(r"C:\mozjpeg\bin\cjpeg-static.exe"),
                Path(r"C:\mozjpeg\bin\cjpeg.exe"),
                Path(r"C:\Program Files\mozjpeg\bin\cjpeg.exe"),
            ])
            if win_tools_dir.is_dir():
                for name in ("cjpeg-static.exe", "cjpeg.exe"):
                    candidates.extend(win_tools_dir.rglob(name))
        else:
            candidates.extend([
                script_dir / "tools" / "mac" / "cjpeg",
                script_dir / "tools" / "cjpeg",
                Path("/opt/homebrew/opt/mozjpeg/bin/cjpeg"),
                Path("/usr/local/opt/mozjpeg/bin/cjpeg"),
            ])

        for cmd_name in ("cjpeg-static.exe", "cjpeg.exe", "cjpeg"):
            found = shutil.which(cmd_name)
            if found:
                candidates.append(Path(found))

        for cand in candidates:
            if _verify_mozjpeg_binary(cand):
                self.cjpeg_path = str(cand)
                return

        if allow_download and is_windows:
            self.cjpeg_path = str(_download_windows_mozjpeg(win_tools_dir))
            return

        if platform.system() == "Darwin":
            hint = "Install MozJPEG via Homebrew: brew install mozjpeg"
        elif is_windows:
            hint = "Place cjpeg-static.exe into tools\\win\\ (or remove --offline to auto-download)."
        else:
            hint = "Install genuine MozJPEG (cjpeg with trellis quantization) and add it to PATH."

        raise RuntimeError(
            "STRICT MODE ERROR: Genuine MozJPEG 'cjpeg' binary was not found.\n"
            "Refusing to fall back to Pillow/standard JPEG to preserve quality consistency.\n"
            f"Fix: {hint}"
        )

    def encode(self, img: Image.Image, quality: int, chroma: str) -> bytes:
        ppm_buf = io.BytesIO()
        img.save(ppm_buf, format="PPM")
        cmd = [
            self.cjpeg_path,
            "-quality", str(quality),
            "-optimize",
            "-baseline",
            "-sample", chroma,
        ]
        proc = subprocess.run(cmd, input=ppm_buf.getvalue(), capture_output=True)
        if proc.returncode != 0 or not proc.stdout.startswith(b"\xff\xd8"):
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"MozJPEG cjpeg failed (exit {proc.returncode}): {err_msg}")
        return proc.stdout


# ---------------------------------------------------------------------------
# Strict Image Decoding & Color Space Conversion
# ---------------------------------------------------------------------------

def to_srgb_8bit(img: Image.Image) -> Image.Image:
    """Convert CMYK, ICC-profiled, 16-bit, palette, RGBA, or grayscale images to 8-bit sRGB."""
    icc = img.info.get("icc_profile")
    if icc and img.mode in ("RGB", "CMYK"):
        src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        return ImageCms.profileToProfile(img, src_profile, _SRGB_PROFILE, outputMode="RGB")

    if img.mode == "RGB":
        return img

    if img.mode.startswith("I;16") or img.mode == "I":
        arr = np.asarray(img, dtype=np.float32)
        max_val = float(arr.max()) if arr.size else 255.0
        scale = 255.0 / max_val if max_val > 255.0 else 1.0
        arr8 = np.clip(arr * scale, 0, 255).astype(np.uint8)
        return Image.fromarray(arr8, mode="L").convert("RGB")

    return img.convert("RGB")


def decode_pdf_image(doc: pymupdf.Document, xref: int, raw: dict) -> Image.Image:
    """Decode PDF image bytes cleanly to 8-bit sRGB; raises RuntimeError on failure."""
    try:
        with Image.open(io.BytesIO(raw["image"])) as im:
            im.load()
            return to_srgb_8bit(im)
    except Exception:
        pass

    try:
        pix = pymupdf.Pixmap(doc, xref)
        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0)
        if pix.n != 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    except Exception as e:
        raise RuntimeError(f"Cannot decode PDF image stream xref={xref}: {e}") from e


def decode_mask_image(doc: pymupdf.Document, smask_xref: int) -> tuple[Image.Image, int]:
    """Decode an 8-bit grayscale SMask; raises RuntimeError on failure."""
    try:
        sraw = doc.extract_image(smask_xref)
        if sraw:
            with Image.open(io.BytesIO(sraw["image"])) as m:
                m.load()
                return m.convert("L"), len(sraw["image"])
    except Exception:
        pass

    try:
        pix = pymupdf.Pixmap(doc, smask_xref)
        if pix.n > 1:
            pix = pymupdf.Pixmap(pymupdf.csGRAY, pix)
        m = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        return m, len(pix.samples)
    except Exception as e:
        raise RuntimeError(f"Cannot decode PDF alpha mask smask_xref={smask_xref}: {e}") from e


# ---------------------------------------------------------------------------
# A4-Equivalence Scaling & Zero-Decode Scanning
# ---------------------------------------------------------------------------

def get_page_scale(page: pymupdf.Page) -> float:
    """Scale oversized canvases (long edge > 13 in, e.g. 656x928 mm) to A4 long edge."""
    w_in = max(page.rect.width / 72.0, 0.01)
    h_in = max(page.rect.height / 72.0, 0.01)
    long_in = max(w_in, h_in)
    if long_in <= OVERSIZED_LONG_EDGE_IN:
        return 1.0
    return A4_LONG_IN / long_in


def scan_image_usage(doc: pymupdf.Document):
    """Zero-decode scan of all unique image xrefs across all pages."""
    xref_usage = {}
    needs_rescale = False

    for page_idx, page in enumerate(doc):
        scale = get_page_scale(page)
        if scale < 0.98:
            needs_rescale = True

        page_w_in = max(page.rect.width / 72.0, 0.01) * scale
        page_h_in = max(page.rect.height / 72.0, 0.01) * scale
        imgs = page.get_images(full=True)

        for item in imgs:
            xref, smask, src_w, src_h, bpc = item[0], item[1], item[2], item[3], item[4]
            if xref <= 0:
                continue

            rects = page.get_image_rects(xref)
            if rects:
                w_in = max(max(r.width for r in rects) / 72.0, 0.01) * scale
                h_in = max(max(r.height for r in rects) / 72.0, 0.01) * scale
            else:
                w_in, h_in = page_w_in, page_h_in

            if xref not in xref_usage:
                xref_usage[xref] = (page_idx, w_in, h_in, smask, src_w, src_h, bpc)
            else:
                p_idx, pw, ph, p_smask, sw, sh, pbpc = xref_usage[xref]
                xref_usage[xref] = (
                    p_idx, max(pw, w_in), max(ph, h_in), p_smask or smask, sw, sh, pbpc
                )

    return xref_usage, needs_rescale


def build_rescaled_doc(src_doc: pymupdf.Document) -> pymupdf.Document:
    """Copy pages onto A4-scaled dimensions preserving vectors, TOC, metadata, and links."""
    out_doc = pymupdf.open()
    for i, page in enumerate(src_doc):
        scale = get_page_scale(page)
        new_w = page.rect.width * scale
        new_h = page.rect.height * scale
        new_page = out_doc.new_page(width=new_w, height=new_h)
        new_page.show_pdf_page(new_page.rect, src_doc, i)

        for link in page.get_links():
            if link.get("kind") == pymupdf.LINK_URI and link.get("uri"):
                r = pymupdf.Rect(link["from"])
                scaled_r = pymupdf.Rect(r.x0 * scale, r.y0 * scale, r.x1 * scale, r.y1 * scale)
                new_page.insert_link({"kind": pymupdf.LINK_URI, "from": scaled_r, "uri": link["uri"]})

    toc = src_doc.get_toc()
    if toc:
        out_doc.set_toc(toc)
    if src_doc.metadata:
        out_doc.set_metadata(src_doc.metadata)
    return out_doc


def safe_replace(src: Path, dst: Path):
    """Atomic file replace with friendly error on Windows file-lock conflicts."""
    try:
        os.replace(src, dst)
    except PermissionError as e:
        src.unlink(missing_ok=True)
        raise PermissionError(
            f"Cannot overwrite '{dst.name}' because it is open in another program (e.g. Adobe Reader/Edge). Close it and retry."
        ) from e


def sanitize_name(name: str) -> str:
    """Ensure folder/file names are valid on both Windows and macOS."""
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in invalid else ch for ch in name).strip(" .")
    return cleaned or "catalogue"


# ---------------------------------------------------------------------------
# Strict Core Optimizer
# ---------------------------------------------------------------------------

def open_unlocked_pdf(pdf_path: Path) -> pymupdf.Document:
    doc = pymupdf.open(pdf_path)
    if doc.is_encrypted:
        if not doc.authenticate(""):
            doc.close()
            raise PermissionError("Password-protected PDF (cannot open without password).")
    if len(doc) == 0:
        doc.close()
        raise ValueError("PDF has 0 pages.")
    return doc


def compress_pdf(input_pdf: Path, output_pdf: Path, profile: dict, encoder: StrictMozJpegEncoder) -> dict:
    start = time.perf_counter()
    orig_file_bytes = input_pdf.stat().st_size

    doc = open_unlocked_pdf(input_pdf)
    tmp_path = output_pdf.with_suffix(".tmp.pdf")

    try:
        xref_usage, needs_rescale = scan_image_usage(doc)

        target_dpi = profile["dpi"]
        quality = profile["quality"]
        chroma = profile["chroma"]
        usm = profile["usm"]

        alpha_stripped = 0
        alpha_downsampled = 0
        replaced_count = 0

        for xref, (page_idx, w_in, h_in, smask_xref, src_w, src_h, bpc) in xref_usage.items():
            # Skip tiny icons/logos and 1-bit monochrome images (QR codes, barcodes)
            if max(src_w, src_h) < 350 or bpc == 1:
                continue

            # Skip PDF image stencils
            if doc.xref_get_key(xref, "ImageMask")[1] == "true":
                continue

            raw = doc.extract_image(xref)
            if not raw:
                raise RuntimeError(f"Failed to extract image xref={xref} on page {page_idx + 1}.")

            orig_bytes = raw["image"]
            smask_id = smask_xref or raw.get("smask", 0)

            mask_img = None
            orig_smask_bytes = 0
            keep_transparency = False

            if smask_id != 0:
                mask_img, orig_smask_bytes = decode_mask_image(doc, smask_id)
                m_arr = np.asarray(mask_img, dtype=np.uint8)
                transparent_frac = float(np.mean(m_arr < 250))
                if transparent_frac >= 0.005:
                    keep_transparency = True
                else:
                    mask_img = None  # >=99.5% opaque dead PNG alpha -> strip safely

            img = decode_pdf_image(doc, xref, raw)

            # Account for 90/270-degree rotated image placements
            rw_in, rh_in = (h_in, w_in) if (src_w > src_h) != (w_in > h_in) else (w_in, h_in)
            eff_dpi = max(src_w / rw_in, src_h / rh_in)

            new_w, new_h = src_w, src_h
            if eff_dpi > target_dpi * 1.03:
                scale = target_dpi / eff_dpi
                new_w = max(1, round(src_w * scale))
                new_h = max(1, round(src_h * scale))
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                if usm:
                    img = img.filter(ImageFilter.UnsharpMask(radius=usm[0], percent=usm[1], threshold=usm[2]))
                if keep_transparency and mask_img is not None:
                    mask_img = mask_img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            elif keep_transparency and mask_img is not None and mask_img.size != (src_w, src_h):
                mask_img = mask_img.resize((src_w, src_h), Image.Resampling.LANCZOS)

            new_jpeg = encoder.encode(img, quality, chroma)

            # Strict per-image no-inflation guard
            orig_total = len(orig_bytes) + orig_smask_bytes
            if keep_transparency and mask_img is not None:
                mask_raw_bytes = mask_img.tobytes()
                new_total = len(new_jpeg) + len(zlib.compress(mask_raw_bytes))
            else:
                mask_raw_bytes = None
                new_total = len(new_jpeg)

            if new_total >= orig_total:
                continue

            doc[page_idx].replace_image(xref, stream=new_jpeg)
            if keep_transparency and mask_raw_bytes is not None:
                new_smask_xref = doc.get_new_xref()
                doc.update_object(
                    new_smask_xref,
                    f"<< /Type /XObject /Subtype /Image /Width {new_w} /Height {new_h} "
                    f"/ColorSpace /DeviceGray /BitsPerComponent 8 >>",
                )
                doc.update_stream(new_smask_xref, mask_raw_bytes, compress=True)
                doc.xref_set_key(xref, "SMask", f"{new_smask_xref} 0 R")
                alpha_downsampled += 1
            elif smask_id != 0:
                doc.xref_set_key(xref, "SMask", "null")
                alpha_stripped += 1
            replaced_count += 1

        # Deterministic save (no relaxed fallback)
        if needs_rescale:
            final_doc = build_rescaled_doc(doc)
            doc.close()
            doc = None
            try:
                final_doc.save(tmp_path, garbage=4, deflate=True, clean=True)
            finally:
                final_doc.close()
        else:
            doc.save(tmp_path, garbage=4, deflate=True, clean=True)
            doc.close()
            doc = None

        # Whole-file no-inflation guard (when canvas was not rescaled)
        kept_original = False
        if not needs_rescale and tmp_path.stat().st_size >= orig_file_bytes:
            tmp_path.unlink(missing_ok=True)
            shutil.copy2(input_pdf, tmp_path)
            kept_original = True

        safe_replace(tmp_path, output_pdf)

    except Exception:
        if doc is not None:
            doc.close()
        if tmp_path.is_file():
            tmp_path.unlink(missing_ok=True)
        raise

    elapsed = time.perf_counter() - start
    size_mb = output_pdf.stat().st_size / (1024 * 1024)

    return {
        "size_mb": size_mb,
        "elapsed": elapsed,
        "a4_rescaled": needs_rescale,
        "alpha_stripped": alpha_stripped,
        "alpha_downsampled": alpha_downsampled,
        "replaced_count": replaced_count,
        "kept_original": kept_original,
    }


# ---------------------------------------------------------------------------
# Strict Adaptive LQ Solver (96 DPI / Q65 Quality Floor)
# ---------------------------------------------------------------------------

class LqCapExceededError(RuntimeError):
    """Raised when a catalogue cannot fit under max_lq_mb above the 96 DPI / Q65 quality floor."""


def build_lq_tier(
    input_pdf: Path,
    mq_pdf: Path,
    mq_size_mb: float,
    lq_pdf: Path,
    num_pages: int,
    max_lq_mb: float,
    encoder: StrictMozJpegEncoder,
):
    """
    Build the highest-quality MozJPEG PDF <= max_lq_mb (reuses MQ if it fits).
    Raises LqCapExceededError if 96 DPI / Q65 still exceeds max_lq_mb.
    """
    if mq_size_mb <= max_lq_mb:
        tmp_path = lq_pdf.with_suffix(".tmp.pdf")
        shutil.copy2(mq_pdf, tmp_path)
        safe_replace(tmp_path, lq_pdf)
        return {"size_mb": mq_size_mb, "elapsed": 0.0}, "reused_MQ"

    budget_kb_pg = (max_lq_mb * 1024.0) / max(num_pages, 1)
    start_idx = len(LQ_LADDER) - 1
    for i, rung in enumerate(LQ_LADDER):
        if rung["est_kb_pg"] <= budget_kb_pg * 1.12:
            start_idx = i
            break

    last_info = None
    last_name = ""
    total_time = 0.0

    for rung in LQ_LADDER[start_idx:]:
        info = compress_pdf(input_pdf, lq_pdf, rung, encoder)
        total_time += info["elapsed"]
        last_info = info
        last_name = rung["name"]
        if info["size_mb"] <= max_lq_mb:
            last_info["elapsed"] = total_time
            return last_info, last_name

    lq_pdf.unlink(missing_ok=True)
    raise LqCapExceededError(
        f"LQ cap exceeded: at minimum quality floor ({last_name}), file is {last_info['size_mb']:.2f} MB "
        f"(limit: {max_lq_mb:.1f} MB). MQ and HQ were saved cleanly — share via Google Drive link or split into 2 volumes."
    )


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def collect_pdfs(inputs: list, out_dir: Path) -> list:
    pdfs = []
    out_resolved = out_dir.resolve()
    for raw in inputs:
        p = Path(raw).resolve()
        if p.is_dir():
            for f in sorted(p.glob("*.pdf")):
                if out_resolved not in f.parents and not f.name.endswith(".tmp.pdf"):
                    pdfs.append(f)
        elif p.is_file() and p.suffix.lower() == ".pdf":
            pdfs.append(p)
        else:
            raise FileNotFoundError(f"Input path not found or not a PDF: {raw}")
    seen, unique = set(), []
    for f in pdfs:
        if f not in seen:
            seen.add(f)
            unique.append(f)
    return unique


def main():
    parser = argparse.ArgumentParser(
        description="Strict MozJPEG PDF Tier Builder: outputs '<Name> - YYYY-MM-DD - LQ/MQ/HQ.pdf'."
    )
    parser.add_argument("inputs", nargs="+", help="Folder of master PDFs or individual PDF file paths")
    parser.add_argument("--out-dir", type=Path, default=Path("./output"), help="Output root folder (default: ./output)")
    parser.add_argument(
        "--max-lq-mb",
        type=float,
        default=18.0,
        help="Strict max size in MB for LQ.pdf (default: 18.0 MB = safe for 25 MB email caps after Base64)",
    )
    parser.add_argument("--date", type=str, default=None, help="Override date stamp (default: YYYY-MM-DD)")
    parser.add_argument("--skip-existing", action="store_true", help="Skip files that already exist")
    parser.add_argument("--offline", action="store_true", help="Do not attempt to auto-download Windows MozJPEG")
    args = parser.parse_args()

    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    date_str = sanitize_name(args.date) if args.date else datetime.now().strftime("%Y-%m-%d")

    try:
        pdfs = collect_pdfs(args.inputs, out_dir)
    except Exception as e:
        sys.exit(f"ERROR: {e}")

    if not pdfs:
        sys.exit("ERROR: No PDF files found. Put your Canva Print (RGB) PDFs into 'masters' and try again.")

    script_dir = Path(__file__).resolve().parent
    try:
        encoder = StrictMozJpegEncoder(script_dir, allow_download=not args.offline)
    except Exception as e:
        sys.exit(f"\n{e}\n")

    print(f"Found {len(pdfs)} catalogue(s)")
    print(f"Encoder:     STRICT MozJPEG ({encoder.cjpeg_path})")
    print(f"Date stamp:  {date_str}")
    print(f"LQ policy:   <= {args.max_lq_mb:.1f} MB (strict floor: 96 DPI / Q65)")
    print(f"HQ policy:   100% UNTOUCHED RAW copy")
    print(f"Output dir:  {out_dir}\n")

    summary_rows = []
    failed = []

    for idx, pdf_path in enumerate(pdfs, 1):
        orig_mb = pdf_path.stat().st_size / (1024 * 1024)
        base_name = sanitize_name(pdf_path.stem)
        cat_dir = out_dir / base_name

        try:
            doc = open_unlocked_pdf(pdf_path)
            num_pages = len(doc)
            sample = doc[min(3, num_pages - 1)]
            src_mm = f"{sample.rect.width * 25.4 / 72:.0f}x{sample.rect.height * 25.4 / 72:.0f}mm"
            doc.close()

            cat_dir.mkdir(parents=True, exist_ok=True)
            p_lq = cat_dir / f"{base_name} - {date_str} - LQ.pdf"
            p_mq = cat_dir / f"{base_name} - {date_str} - MQ.pdf"
            p_hq = cat_dir / f"{base_name} - {date_str} - HQ.pdf"

            print(f"[{idx}/{len(pdfs)}] {pdf_path.name} ({num_pages} pgs, {src_mm}, {orig_mb:.2f} MB) -> {base_name}/", flush=True)

            # 1. MQ (Fixed 150 DPI Crisp)
            if args.skip_existing and p_mq.is_file():
                mq_info = {
                    "size_mb": p_mq.stat().st_size / (1024 * 1024),
                    "elapsed": 0.0, "a4_rescaled": False,
                    "alpha_stripped": 0, "alpha_downsampled": 0, "kept_original": False,
                }
            else:
                mq_info = compress_pdf(pdf_path, p_mq, MQ_PROFILE, encoder)

            # 2. HQ (100% untouched byte-for-byte copy — completed BEFORE LQ so folder is never missing HQ)
            if not (args.skip_existing and p_hq.is_file()):
                tmp_hq = p_hq.with_suffix(".tmp.pdf")
                shutil.copy2(pdf_path, tmp_hq)
                safe_replace(tmp_hq, p_hq)

            notes = []
            if mq_info["a4_rescaled"]:
                notes.append("A4-rescaled")
            if mq_info["alpha_stripped"]:
                notes.append(f"alpha-stripped({mq_info['alpha_stripped']})")
            if mq_info["alpha_downsampled"]:
                notes.append(f"alpha-shrunk({mq_info['alpha_downsampled']})")
            if mq_info["kept_original"]:
                notes.append("kept-orig")

            # 3. LQ (Strict <= max_lq_mb with 96 DPI / Q65 quality floor)
            lq_mb_val = None
            lq_rung = ""
            try:
                if args.skip_existing and p_lq.is_file():
                    lq_size = p_lq.stat().st_size / (1024 * 1024)
                    if lq_size > args.max_lq_mb:
                        raise LqCapExceededError(
                            f"Cached LQ file exceeds cap ({lq_size:.2f} MB > {args.max_lq_mb:.1f} MB)."
                        )
                    lq_info, lq_rung = {"size_mb": lq_size, "elapsed": 0.0}, "cached"
                else:
                    lq_info, lq_rung = build_lq_tier(
                        pdf_path, p_mq, mq_info["size_mb"], p_lq,
                        num_pages, args.max_lq_mb, encoder,
                    )
                lq_mb_val = round(lq_info["size_mb"], 2)
                lq_line = f"   LQ: {lq_info['size_mb']:>6.2f} MB [{lq_rung}] ({lq_info['elapsed']:.1f}s) -> {p_lq.name}"
            except LqCapExceededError as lq_err:
                lq_rung = "SKIPPED (>cap at 96dpi)"
                notes.append("LQ_CAP_EXCEEDED")
                failed.append((pdf_path.name, str(lq_err)))
                lq_line = f"   LQ: !! SKIPPED — {lq_err}"

            note_str = f" | Notes: {', '.join(notes)}" if notes else ""
            print(
                f"{lq_line}\n"
                f"   MQ: {mq_info['size_mb']:>6.2f} MB [150dpi_q78] ({mq_info['elapsed']:.1f}s) -> {p_mq.name}\n"
                f"   HQ: {orig_mb:>6.2f} MB [untouched] -> {p_hq.name}{note_str}\n",
                flush=True,
            )

            summary_rows.append({
                "catalogue": pdf_path.name,
                "output_folder": base_name,
                "date": date_str,
                "pages": num_pages,
                "src_mm": src_mm,
                "lq_mb": "" if lq_mb_val is None else lq_mb_val,
                "lq_profile": lq_rung,
                "mq_mb": round(mq_info["size_mb"], 2),
                "hq_mb": round(orig_mb, 2),
                "notes": "; ".join(notes),
            })

        except Exception as e:
            print(f"   !! ERROR on {pdf_path.name}: {e}\n", flush=True)
            failed.append((pdf_path.name, str(e)))

    if summary_rows:
        csv_path = out_dir / "build_summary.csv"
        with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
            writer.writeheader()
            writer.writerows(summary_rows)

        print("=" * 102)
        print(f"{'Catalogue':<38} {'Pgs':>4} {'LQ':>9} {'MQ':>8} {'HQ':>8}  {'LQ Profile'}")
        print("-" * 102)
        for r in summary_rows:
            lq_disp = "SKIPPED" if r["lq_mb"] == "" else f"{r['lq_mb']:.1f}M"
            print(
                f"{r['catalogue'][:37]:<38} {r['pages']:>4} "
                f"{lq_disp:>9} {r['mq_mb']:>7.1f}M {r['hq_mb']:>7.1f}M  {r['lq_profile']}"
            )
        print("=" * 102)
        print(f"Summary saved to: {csv_path}")

    if failed:
        print(f"\nERRORS ({len(failed)}/{len(pdfs)} need attention):")
        for name, err in failed:
            print(f"  - {name}: {err}")
        sys.exit(1)


if __name__ == "__main__":
    main()
