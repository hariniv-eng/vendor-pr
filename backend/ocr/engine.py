"""Offline OCR with RapidOCR — runs on this machine, no external API.

Two model sizes are used:
  * fast  (small, bundled with the pip package): only to detect page orientation
  * accurate (medium, ~140 MB): the actual reading. Downloaded once on first use
    (or ahead of time with `python tools/download_models.py`), then fully offline.
Set OCR_QUALITY=fast in .env to use only the small models.

Born-digital PDFs are read from their text layer; scanned PDFs are rendered and OCR'd."""
from __future__ import annotations

import io
import logging
import os
import threading
from dataclasses import dataclass

import numpy as np
import pymupdf
from PIL import Image, ImageOps

MAX_PDF_PAGES = 3
RENDER_DPI = 300
MAX_SIDE = 3600
RETRY_BELOW = 0.93  # re-read lines whose confidence is below this from an enlarged crop
log = logging.getLogger("pr-app.ocr")


@dataclass
class Box:
    text: str
    score: float
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class Row:
    text: str
    score: float  # lowest score of the boxes in this row


_engines: dict = {}
_lock = threading.Lock()


def _get_engine(kind: str = "accurate"):
    """Call only while holding _lock (one inference at a time)."""
    if os.getenv("OCR_QUALITY", "high").lower() == "fast":
        kind = "fast"
    if kind not in _engines:
        from rapidocr import RapidOCR  # heavy import, load once
        params = {"Global.log_level": "warning"}
        if kind == "accurate":
            from rapidocr.utils.typings import ModelType, OCRVersion
            params.update({"Det.model_type": ModelType.MEDIUM, "Rec.model_type": ModelType.MEDIUM,
                           "Det.ocr_version": OCRVersion.PPOCRV6, "Rec.ocr_version": OCRVersion.PPOCRV6})
            try:
                _engines[kind] = RapidOCR(params=params)
            except Exception:  # medium models not downloadable here: fall back, keep working
                log.warning("Medium OCR models unavailable; using the small bundled models")
                _engines[kind] = _get_engine("fast")
        else:
            _engines[kind] = RapidOCR(params=params)
    return _engines[kind]


def _to_boxes(res) -> list[Box]:
    if res is None or res.txts is None:
        return []
    out = []
    for box, txt, sc in zip(res.boxes, res.txts, res.scores):
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        out.append(Box(str(txt), float(sc), min(xs), min(ys), max(xs), max(ys)))
    return out


def _run(img: Image.Image, use_cls: bool = True, kind: str = "accurate") -> list[Box]:
    arr = np.ascontiguousarray(np.array(img)[:, :, ::-1])  # RGB -> BGR
    with _lock:
        return _to_boxes(_get_engine(kind)(arr, use_det=True, use_cls=use_cls, use_rec=True))


def _reread(img: Image.Image, b: Box) -> Box:
    """Second look at a weak line: crop it with a margin, enlarge, sharpen contrast, re-recognise."""
    h = b.y1 - b.y0
    pad = max(4, int(h * 0.25))
    crop = img.crop((max(0, int(b.x0) - pad), max(0, int(b.y0) - pad),
                     min(img.width, int(b.x1) + pad), min(img.height, int(b.y1) + pad)))
    if crop.height < 64:
        f = 64 / max(crop.height, 1)
        crop = crop.resize((int(crop.width * f), 64), Image.LANCZOS)
    crop = ImageOps.autocontrast(crop.convert("L"), cutoff=1).convert("RGB")
    arr = np.ascontiguousarray(np.array(crop)[:, :, ::-1])
    with _lock:
        res = _get_engine("accurate")(arr, use_det=False, use_cls=True, use_rec=True)
    if res is None or not res.txts:
        return b
    txt, sc = str(res.txts[0]), float(res.scores[0])
    if sc > b.score + 0.02 and len(txt.strip()) >= 0.6 * len(b.text.strip()):
        return Box(txt, sc, b.x0, b.y0, b.x1, b.y1)
    return b


def _is_tall(b: Box) -> bool:
    return (b.y1 - b.y0) > 1.5 * (b.x1 - b.x0)


def _orientation_quality(boxes: list[Box]) -> int:
    """Number of confidently-read horizontal lines. Measured with the line classifier OFF,
    so upside-down text scores badly and the wrong rotation can't look good."""
    if not boxes or sum(_is_tall(b) for b in boxes) > len(boxes) / 2:
        return -1
    return sum(1 for b in boxes if b.score > 0.9 and not _is_tall(b))


def detect_rotation(img: Image.Image) -> int:
    """Degrees (counter-clockwise) to rotate a sideways / upside-down photo or scan."""
    small = img.copy()
    small.thumbnail((1200, 1200))
    base = _run(small, use_cls=False, kind="fast")
    tall = base and sum(_is_tall(b) for b in base) > len(base) / 2
    if tall:
        candidates = (90, 270)
    elif base and sum(b.score > 0.9 for b in base) >= 0.6 * len(base):
        return 0  # upright and reading well: skip extra passes
    else:
        candidates = (0, 180)
    scored = {r: _orientation_quality(base if r == 0 else _run(small.rotate(r, expand=True), use_cls=False, kind="fast"))
              for r in candidates}
    return max(scored, key=scored.get)


def _ocr_image(img: Image.Image) -> list[Box]:
    img = ImageOps.exif_transpose(img).convert("RGB")
    longest = max(img.size)
    if longest > MAX_SIDE:
        img.thumbnail((MAX_SIDE, MAX_SIDE))
    elif longest < 1000:
        f = 1000 / longest
        img = img.resize((int(img.width * f), int(img.height * f)), Image.LANCZOS)
    rot = detect_rotation(img)
    if rot:
        img = img.rotate(rot, expand=True)
    # vertical side text (e.g. a date printed sideways in the margin) would pollute the lines
    boxes = [b for b in _run(img) if not _is_tall(b)]
    return [_reread(img, b) if b.score < RETRY_BELOW else b for b in boxes]


def _is_scanned(page) -> bool:
    """True if the page is mostly a picture. Scanners often add a junk text layer to such
    PDFs, so for these we ignore the text layer and OCR the image ourselves."""
    area = page.rect.width * page.rect.height or 1
    covered = 0.0
    for info in page.get_image_info():
        x0, y0, x1, y1 = info["bbox"]
        covered += max(0, x1 - x0) * max(0, y1 - y0)
    return covered / area > 0.5


def _pdf_boxes(data: bytes) -> list[list[Box]]:
    pages = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in list(doc)[:MAX_PDF_PAGES]:
            text = page.get_text("text").strip()
            if len(text) > 30 and not _is_scanned(page):  # born-digital PDF: exact text
                boxes = []
                for b in page.get_text("dict")["blocks"]:
                    for line in b.get("lines", []):
                        t = "".join(s["text"] for s in line["spans"]).strip()
                        if t:
                            x0, y0, x1, y1 = line["bbox"]
                            boxes.append(Box(t, 0.99, x0, y0, x1, y1))
                pages.append(boxes)
            else:  # scanned PDF: render and OCR
                pix = page.get_pixmap(dpi=RENDER_DPI)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                pages.append(_ocr_image(img))
    return pages


def group_rows(boxes: list[Box]) -> list[Row]:
    """Group boxes into visual lines (top-to-bottom, left-to-right)."""
    if not boxes:
        return []
    boxes = sorted(boxes, key=lambda b: (b.y0 + b.y1) / 2)
    rows: list[list[Box]] = []
    for b in boxes:
        yc, h = (b.y0 + b.y1) / 2, max(b.y1 - b.y0, 1)
        if rows:
            last = rows[-1]
            lyc = sum((x.y0 + x.y1) / 2 for x in last) / len(last)
            lh = sum(max(x.y1 - x.y0, 1) for x in last) / len(last)
            if abs(yc - lyc) < 0.5 * min(h, lh):
                last.append(b)
                continue
        rows.append([b])
    out = []
    for r in rows:
        r.sort(key=lambda b: b.x0)
        out.append(Row(" ".join(b.text for b in r).strip(), min(b.score for b in r)))
    return out


def read_rows(data: bytes, mime: str) -> list[Row]:
    if mime == "application/pdf":
        rows = []
        for page in _pdf_boxes(data):
            rows.extend(group_rows(page))
        return rows
    img = Image.open(io.BytesIO(data))
    return group_rows(_ocr_image(img))


def warm_up():
    """Load (and on first run, download) the OCR models ahead of the first request."""
    with _lock:
        _get_engine("fast")
        _get_engine("accurate")
