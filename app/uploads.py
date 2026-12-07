"""Uploaded room files: validation, local extraction (with OCR fallback), vision prep, and Chroma chunking."""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from . import db
from .config import settings
from .knowledge import chunk_document, pm, read_text

log = logging.getLogger("war-room.uploads")

DOC_EXTS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}
IMAGE_EXTS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
SUPPORTED_UPLOAD_EXTS = {**DOC_EXTS, **IMAGE_EXTS}

MAX_OCR_PAGES = 25
MAX_VISION_FALLBACK_PAGES = 4
VISION_MAX_BYTES = 3_500_000  # safely below Anthropic's 5 MB base64 (~3.75 MB binary) per-image limit
VISION_MAX_SIDE = 2400


class UploadError(Exception):
    """Friendly Hebrew validation error returned as HTTP 400."""


def sanitize_filename(name: str) -> str:
    base = Path(name or "file").name.strip()
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)
    return base[:180] or "file"


def validate_upload_meta(filename: str, size: int) -> tuple[str, str, str, str]:
    clean_name = sanitize_filename(filename)
    ext = Path(clean_name).suffix.lower()
    if ext not in SUPPORTED_UPLOAD_EXTS:
        shown = ext or "ללא סיומת"
        raise UploadError(
            f"סוג הקובץ ({shown}) של „{clean_name}” אינו נתמך. "
            "סוגים נתמכים: PDF, DOCX, PPTX, XLSX, CSV, TXT, MD ותמונות PNG, JPG, WEBP."
        )
    if size <= 0:
        raise UploadError(f"הקובץ „{clean_name}” ריק (0 בתים).")
    if size > settings.upload_max_bytes:
        mb = size / (1024 * 1024)
        raise UploadError(
            f"הקובץ „{clean_name}” גדול מדי ({mb:.1f} מ״ב) – המגבלה היא {settings.upload_max_mb} מ״ב לקובץ."
        )
    kind = "image" if ext in IMAGE_EXTS else "document"
    mime = SUPPORTED_UPLOAD_EXTS[ext]
    return clean_name, ext, mime, kind


# --------------------------------------------------------------------------- Windows native WinRT OCR fallback
_WIN_OCR_PS = r"""
param([string]$Dir)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, [Type]$t) {
  $m = $asTaskGeneric.MakeGenericMethod($t)
  $task = $m.Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
  return $task.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {
  $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
  if ($langs.Count -gt 0) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0]) }
}
$out = @{}
if ($engine) {
  foreach ($f in (Get-ChildItem -Path $Dir -Filter '*.png' | Sort-Object Name)) {
    $sf = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($f.FullName)) ([Windows.Storage.StorageFile])
    $stream = Await ($sf.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    $lines = @($res.Lines | ForEach-Object { $_.Text })
    $out[$f.BaseName] = ($lines -join "`n")
    $stream.Dispose()
  }
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out | ConvertTo-Json -Compress
"""


def _run_windows_ocr(png_by_key: dict[str, bytes]) -> dict[str, str]:
    if not png_by_key:
        return {}
    try:
        with tempfile.TemporaryDirectory(prefix="warroom_ocr_") as tmp:
            tmp_path = Path(tmp)
            ps_file = tmp_path / "ocr.ps1"
            ps_file.write_text(_WIN_OCR_PS, encoding="utf-8-sig")
            for key, data in png_by_key.items():
                (tmp_path / f"{key}.png").write_bytes(data)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file), "-Dir", str(tmp_path)],
                capture_output=True,
                timeout=45,
            )
            if proc.returncode != 0:
                log.warning("Windows OCR exited %s: %s", proc.returncode, proc.stderr.decode("utf-8", errors="ignore")[:200])
                return {}
            raw = proc.stdout.decode("utf-8", errors="ignore").strip()
            if not raw:
                return {}
            parsed = json.loads(raw)
            return {str(k): str(v).strip() for k, v in parsed.items()} if isinstance(parsed, dict) else {}
    except Exception as exc:
        log.warning("Windows OCR fallback failed: %s", exc)
        return {}


# --------------------------------------------------------------------------- Document extractors
def _extract_pdf(path: Path, file_id: str) -> dict[str, Any]:
    import pymupdf as fitz

    try:
        doc = fitz.open(path)
    except Exception as exc:
        log.warning("PDF open failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא ניתן לפתוח את קובץ ה-PDF (ייתכן שהקובץ פגום)."}

    try:
        if doc.is_encrypted and not doc.authenticate(""):
            return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ ה-PDF מוגן בסיסמה ולא ניתן לקריאה."}
        total = len(doc)
        if total == 0:
            return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ ה-PDF אינו מכיל עמודים."}

        page_texts: dict[int, str] = {}
        scanned_pages: list[int] = []
        rendered_pngs: dict[int, bytes] = {}

        for idx in range(total):
            pno = idx + 1
            txt = (doc[idx].get_text("text") or "").strip()
            if len(re.sub(r"\s+", "", txt)) >= 20:
                page_texts[pno] = txt
            else:
                scanned_pages.append(pno)
                if len(rendered_pngs) < MAX_OCR_PAGES:
                    pix = doc[idx].get_pixmap(dpi=180, alpha=False)
                    rendered_pngs[pno] = pix.tobytes("png")

        ocr_used = False
        unreadable_pages: list[int] = []
        extra_images: list[str] = []

        if scanned_pages:
            ocr_map = _run_windows_ocr({f"p{pno}": png for pno, png in rendered_pngs.items()})
            for pno in scanned_pages:
                ocr_txt = (ocr_map.get(f"p{pno}") or "").strip()
                if len(re.sub(r"\s+", "", ocr_txt)) >= 12:
                    page_texts[pno] = f"(זיהוי טקסט OCR)\n{ocr_txt}"
                    ocr_used = True
                else:
                    # Save up to 4 scanned/visual pages for direct Vision inspection when attached
                    if pno in rendered_pngs and len(extra_images) < MAX_VISION_FALLBACK_PAGES:
                        snap_name = f"{file_id}_page_{pno}.png"
                        (settings.uploads_dir / snap_name).write_bytes(rendered_pngs[pno])
                        extra_images.append(snap_name)
                    else:
                        unreadable_pages.append(pno)

        sections = [f"### עמוד {pno}\n{page_texts[pno]}" for pno in sorted(page_texts)]
        full_text = "\n\n".join(sections).strip()

        notes: list[str] = []
        if ocr_used:
            notes.append("בוצע זיהוי טקסט (OCR) לעמודים סרוקים.")
        if extra_images:
            notes.append(f"{len(extra_images)} עמודים סרוקים/חזותיים נשמרו גם לקריאה ישירה של המודל (Vision).")
        if unreadable_pages:
            sample = ", ".join(map(str, unreadable_pages[:8])) + ("…" if len(unreadable_pages) > 8 else "")
            notes.append(f"לא נמצא טקסט קריא בעמודים: {sample}.")

        if not full_text and not extra_images:
            return {
                "status": "error",
                "text": "",
                "ocr_used": ocr_used,
                "extra_images": [],
                "note": "לא נמצא טקסט קריא בקובץ ה-PDF (גם לאחר ניסיון OCR).",
            }

        status = "partial" if unreadable_pages else "ready"
        return {
            "status": status,
            "text": full_text,
            "ocr_used": ocr_used,
            "extra_images": extra_images,
            "note": " ".join(notes),
        }
    finally:
        doc.close()


def _table_to_md(rows: list[list[str]]) -> str:
    cleaned = [[re.sub(r"\s+", " ", (c or "")).strip() for c in r] for r in rows]
    cleaned = [r for r in cleaned if any(r)]
    if not cleaned:
        return ""
    width = max(len(r) for r in cleaned)
    norm = [r + [""] * (width - len(r)) for r in cleaned]
    lines = [" | ".join(norm[0]), " | ".join(["---"] * width)]
    for r in norm[1:]:
        lines.append(" | ".join(r))
    return "\n".join(lines)


def _extract_docx(path: Path) -> dict[str, Any]:
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc = docx.Document(str(path))
    except Exception as exc:
        log.warning("DOCX open failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא ניתן לפתוח את קובץ ה-DOCX (ייתכן שהוא פגום או מוגן בסיסמה)."}

    blocks: list[str] = []
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            txt = (p.text or "").strip()
            if not txt:
                continue
            style = (p.style.name if p.style else "") or ""
            if style.startswith("Heading 1"):
                blocks.append(f"# {txt}")
            elif style.startswith("Heading 2"):
                blocks.append(f"## {txt}")
            elif style.startswith("Heading"):
                blocks.append(f"### {txt}")
            else:
                blocks.append(txt)
        elif isinstance(child, CT_Tbl):
            t = Table(child, doc)
            md = _table_to_md([[cell.text for cell in row.cells] for row in t.rows])
            if md:
                blocks.append(md)

    text = "\n\n".join(blocks).strip()
    if not text:
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ ה-DOCX אינו מכיל טקסט קריא."}
    return {"status": "ready", "text": text, "ocr_used": False, "extra_images": [], "note": ""}


def _extract_pptx(path: Path) -> dict[str, Any]:
    from pptx import Presentation

    try:
        prs = Presentation(str(path))
    except Exception as exc:
        log.warning("PPTX open failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא ניתן לפתוח את מצגת ה-PPTX (ייתכן שהקובץ פגום)."}

    slides_out: list[str] = []
    empty_slides: list[int] = []
    for idx, slide in enumerate(prs.slides, 1):
        title = ""
        if slide.shapes.title and slide.shapes.title.text:
            title = slide.shapes.title.text.strip()
        parts: list[str] = []
        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if getattr(shape, "has_text_frame", False):
                t = "\n".join(p.text.strip() for p in shape.text_frame.paragraphs if p.text and p.text.strip())
                if t:
                    parts.append(t)
            if getattr(shape, "has_table", False):
                md = _table_to_md([[c.text for c in r.cells] for r in shape.table.rows])
                if md:
                    parts.append(md)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"[הערות דובר]: {notes}")

        head = f"## שקופית {idx}" + (f": {title}" if title else "")
        body = "\n\n".join(parts).strip()
        if title or body:
            slides_out.append(f"{head}\n{body}".strip())
        else:
            empty_slides.append(idx)

    text = "\n\n".join(slides_out).strip()
    if not text:
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא נמצא טקסט במצגת ה-PPTX (ייתכן שהיא מכילה תמונות בלבד)."}
    note = ""
    status = "ready"
    if empty_slides:
        sample = ", ".join(map(str, empty_slides[:8])) + ("…" if len(empty_slides) > 8 else "")
        note = f"שקופיות ללא טקסט (תמונות/גרפיקה בלבד): {sample}."
        status = "partial"
    return {"status": status, "text": text, "ocr_used": False, "extra_images": [], "note": note}


def _fmt_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return re.sub(r"\s+", " ", str(v)).strip()


def _extract_xlsx(path: Path) -> dict[str, Any]:
    import openpyxl

    try:
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    except Exception as exc:
        log.warning("XLSX open failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא ניתן לפתוח את קובץ ה-XLSX (ייתכן שהוא פגום או מוגן בסיסמה)."}

    try:
        sheets_out: list[str] = []
        for name in wb.sheetnames:
            ws = wb[name]
            rows: list[list[str]] = []
            for raw_row in ws.iter_rows(values_only=True):
                vals = [_fmt_cell(c) for c in raw_row]
                while vals and vals[-1] == "":
                    vals.pop()
                if any(vals):
                    rows.append(vals)
            if not rows:
                continue
            md = _table_to_md(rows)
            if md:
                sheets_out.append(f"## גיליון: {name} ({_row_count_label(rows)})\n{md}")
        text = "\n\n".join(sheets_out).strip()
        if not text:
            return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ ה-Excel ריק (לא נמצאו תאים עם נתונים)."}
        return {"status": "ready", "text": text, "ocr_used": False, "extra_images": [], "note": ""}
    finally:
        wb.close()


def _row_count_label(rows: list[list[str]]) -> str:
    """The first row is rendered as the table header, so count only the data rows below it."""
    data_rows = max(len(rows) - 1, 0)
    return f"שורת כותרת + {data_rows} שורות נתונים"


def _extract_csv(path: Path) -> dict[str, Any]:
    try:
        raw = read_text(path)
        if not raw.strip():
            return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ ה-CSV ריק."}
        sample = raw[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except Exception:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(raw), dialect)
        rows = [[c.strip() for c in r] for r in reader if any(c.strip() for c in r)]
        if not rows:
            return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ ה-CSV אינו מכיל שורות נתונים."}
        md = _table_to_md(rows)
        return {"status": "ready", "text": f"## טבלת CSV ({_row_count_label(rows)})\n{md}", "ocr_used": False, "extra_images": [], "note": ""}
    except Exception as exc:
        log.warning("CSV parse failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא ניתן לפענח את קובץ ה-CSV."}


def _extract_plain(path: Path) -> dict[str, Any]:
    try:
        txt = read_text(path).strip()
        if not txt:
            return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "הקובץ אינו מכיל טקסט."}
        return {"status": "ready", "text": txt, "ocr_used": False, "extra_images": [], "note": ""}
    except Exception as exc:
        log.warning("Text read failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "לא ניתן לקרוא את קובץ הטקסט."}


def _inspect_image(path: Path) -> dict[str, Any]:
    from PIL import Image

    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im2:
            w, h = im2.size
        return {"status": "ready", "text": "", "ocr_used": False, "extra_images": [], "note": f"תמונה ({w}×{h} פיקסלים) – מועברת ישירות למודל כקלט חזותי (Vision)."}
    except Exception as exc:
        log.warning("Image verify failed (%s): %s", path.name, exc)
        return {"status": "error", "text": "", "ocr_used": False, "extra_images": [], "note": "קובץ התמונה פגום ולא ניתן לקריאה."}


def prepare_vision_payload(path: Path, mime: str, label_name: str) -> dict[str, Any] | None:
    """Return {'name': label_name, 'media_type': ..., 'data': bytes}, downscaling only if needed for API limits."""
    if not path.exists():
        return None
    return vision_payload_from_bytes(path.read_bytes(), mime, label_name)


def render_pdf_pages_for_vision(path: Path, label_name: str, max_pages: int) -> list[dict[str, Any]]:
    """Render the first pages of a PDF as images so a reviewer (Lior) can see layout, colors and typography."""
    out: list[dict[str, Any]] = []
    if max_pages <= 0 or not path.exists():
        return out
    try:
        import pymupdf as fitz

        with fitz.open(path) as doc:
            for i in range(min(max_pages, doc.page_count)):
                pix = doc[i].get_pixmap(dpi=110)
                payload = vision_payload_from_bytes(pix.tobytes("png"), "image/png", f"{label_name} (עמוד {i + 1})")
                if payload:
                    out.append(payload)
    except Exception as exc:
        log.warning("PDF page render failed for %s: %s", label_name, exc)
    return out


# --------------------------------------------------------------------------- PPTX -> PDF preview (so Lior can SEE slides)
PPTX_PREVIEW_TIMEOUT_S = 120
_pptx_lock = threading.Lock()  # PowerPoint COM is single-instance; convert one deck at a time

_PPT_COM_SCRIPT = r"""
param([string]$src, [string]$dst)
$ErrorActionPreference = 'Stop'
$ppt = New-Object -ComObject PowerPoint.Application
try {
  $pres = $ppt.Presentations.Open($src, -1, 0, 0)   # ReadOnly, not Untitled, no window
  try { $pres.SaveAs($dst, 32) } finally { $pres.Close() }  # 32 = ppSaveAsPDF
} finally {
  if ($ppt.Presentations.Count -eq 0) { $ppt.Quit() }  # never close a PowerPoint the user has open
}
"""


def pptx_preview_path(stored_name: str) -> Path:
    return settings.uploads_dir / f"{stored_name}.preview.pdf"


def _soffice_path() -> str | None:
    import shutil

    for cand in (
        shutil.which("soffice"),
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if cand and Path(cand).exists():
            return cand
    return None


def ensure_pptx_preview(stored_name: str) -> Path | None:
    """Convert an uploaded PPTX to a PDF preview locally (PowerPoint, else LibreOffice). Cached next to the file."""
    src = settings.uploads_dir / stored_name
    dst = pptx_preview_path(stored_name)
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    if not src.exists():
        return None
    with _pptx_lock:
        if dst.exists() and dst.stat().st_size > 0:  # converted while we waited
            return dst
        tmp = dst.with_name(dst.stem + ".tmp.pdf")
        tmp.unlink(missing_ok=True)
        try:
            with tempfile.TemporaryDirectory() as td:
                script = Path(td) / "pptx2pdf.ps1"
                script.write_text(_PPT_COM_SCRIPT, encoding="utf-8-sig")
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-File", str(script), str(src.resolve()), str(tmp.resolve())],
                    capture_output=True, timeout=PPTX_PREVIEW_TIMEOUT_S, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if not (tmp.exists() and tmp.stat().st_size > 0):
                    soffice = _soffice_path()
                    if soffice:
                        subprocess.run(
                            [soffice, "--headless", "--convert-to", "pdf", "--outdir", td, str(src.resolve())],
                            capture_output=True, timeout=PPTX_PREVIEW_TIMEOUT_S, check=False,
                        )
                        produced = Path(td) / (src.stem + ".pdf")
                        if produced.exists():
                            produced.replace(tmp)
            if tmp.exists() and tmp.stat().st_size > 0:
                tmp.replace(dst)
                return dst
            log.warning("PPTX preview: no converter produced a PDF for %s (PowerPoint/LibreOffice missing?)", stored_name)
        except Exception as exc:
            log.warning("PPTX preview failed for %s: %s", stored_name, exc)
        finally:
            tmp.unlink(missing_ok=True)
    return None


def vision_payload_from_bytes(raw: bytes, mime: str, label_name: str) -> dict[str, Any] | None:
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(raw)) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            if len(raw) <= VISION_MAX_BYTES and max(w, h) <= VISION_MAX_SIDE and mime in ("image/png", "image/jpeg", "image/webp"):
                return {"name": label_name, "media_type": mime, "data": raw}
            if max(w, h) > VISION_MAX_SIDE:
                scale = VISION_MAX_SIDE / float(max(w, h))
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            if im.mode not in ("RGB", "L"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                if "A" in im.getbands():
                    bg.paste(im, mask=im.getchannel("A"))
                else:
                    bg.paste(im.convert("RGB"))
                im = bg
            elif im.mode == "L":
                im = im.convert("RGB")
            for quality in (86, 74, 60):
                buf = io.BytesIO()
                im.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
                if len(data) <= VISION_MAX_BYTES or quality == 60:
                    return {"name": label_name, "media_type": "image/jpeg", "data": data}
    except Exception as exc:
        log.warning("Vision prep failed for %s: %s", label_name, exc)
    return None


# --------------------------------------------------------------------------- Local Chroma index for long uploaded files
class UploadsVectorStore:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._collection = None
        self._provider: str | None = None

    def _get_collection(self):
        import chromadb
        from chromadb.config import Settings as ChromaSettings

        prov = pm.provider
        if self._collection is not None and self._provider == prov:
            return self._collection
        self._provider = prov
        model = settings.embedding_model if prov == "gemini" else "minilm"
        name = re.sub(r"[^a-zA-Z0-9_-]", "_", f"uploads_{prov}_{model}")[:60]
        client = chromadb.PersistentClient(
            path=str(settings.data_dir / "chroma"),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self._collection = client.get_or_create_collection(name=name, metadata={"hnsw:space": "cosine"})
        return self._collection

    def _embed(self, texts: list[str], task: str) -> list[list[float]]:
        # Ensure pm._provider matches before delegating to shared embedder
        pm._provider = pm.provider
        return pm._embed(texts, task)

    def index_file(self, file_id: str, filename: str, ext: str, text: str) -> int:
        items = chunk_document(text, ext, settings.chunk_size, settings.chunk_overlap)
        if not items:
            return 0
        with self.lock:
            coll = self._get_collection()
            coll.delete(where={"file_id": file_id})
            docs = [it["text"] for it in items]
            vecs = self._embed(docs, "RETRIEVAL_DOCUMENT")
            coll.add(
                ids=[f"{file_id}::{i}" for i in range(len(items))],
                documents=docs,
                embeddings=vecs,
                metadatas=[
                    {
                        "file_id": file_id,
                        "filename": filename,
                        "chunk": i,
                        "heading": (it.get("heading") or "")[:160],
                    }
                    for i, it in enumerate(items)
                ],
            )
        return len(items)

    def remove_file(self, file_id: str) -> None:
        with self.lock:
            try:
                coll = self._get_collection()
                coll.delete(where={"file_id": file_id})
            except Exception as exc:
                log.warning("Failed deleting upload chunks for %s: %s", file_id, exc)

    def ensure_synced(self) -> None:
        """Verify chunked files in SQLite exist in Chroma on startup."""
        try:
            chunked_files = [f for f in db.list_files(include_text=True) if f.get("is_chunked") and f.get("extracted_text")]
            if not chunked_files:
                return
            with self.lock:
                coll = self._get_collection()
                for f in chunked_files:
                    existing = coll.get(where={"file_id": f["id"]}, limit=1)
                    if not existing or not existing.get("ids"):
                        log.info("Re-indexing chunked upload %s (%s)", f["name"], f["id"])
                        self.index_file(f["id"], f["name"], f["ext"], f["extracted_text"])
        except Exception as exc:
            log.warning("Uploads vector sync check failed: %s", exc)

    def retrieve(self, queries: str | list[str], file_ids: list[str], k: int) -> list[dict[str, Any]]:
        q_list = [queries] if isinstance(queries, str) else [q for q in queries if q and q.strip()]
        if not q_list or not file_ids:
            return []
        where_filter: dict[str, Any] = (
            {"file_id": file_ids[0]} if len(file_ids) == 1 else {"file_id": {"$in": list(file_ids)}}
        )
        with self.lock:
            coll = self._get_collection()
            total = coll.count()
            if total == 0:
                return []
            vecs = self._embed(q_list, "RETRIEVAL_QUERY")
            res = coll.query(
                query_embeddings=vecs,
                n_results=min(max(k, len(file_ids) * 2), total),
                where=where_filter,
            )

        best: dict[tuple[str, int], dict[str, Any]] = {}
        for docs, metas, dists in zip(res["documents"], res["metadatas"], res["distances"]):
            for doc, meta, dist in zip(docs, metas, dists):
                key = (meta["file_id"], int(meta.get("chunk", 0)))
                if key not in best or dist < best[key]["distance"]:
                    best[key] = {
                        "file_id": meta["file_id"],
                        "filename": meta["filename"],
                        "chunk": int(meta.get("chunk", 0)),
                        "heading": meta.get("heading", ""),
                        "text": doc,
                        "distance": dist,
                    }
        return sorted(best.values(), key=lambda h: h["distance"])[:k]


uploads_index = UploadsVectorStore()


# --------------------------------------------------------------------------- High-level ingest & delete
def ingest_upload(filename: str, data: bytes) -> dict[str, Any]:
    clean_name, ext, mime, kind = validate_upload_meta(filename, len(data))
    file_id = uuid.uuid4().hex[:12]
    stored_name = f"{file_id}_{clean_name}"
    dest = settings.uploads_dir / stored_name
    dest.write_bytes(data)

    if kind == "image":
        info = _inspect_image(dest)
    elif ext == ".pdf":
        info = _extract_pdf(dest, file_id)
    elif ext == ".docx":
        info = _extract_docx(dest)
    elif ext == ".pptx":
        info = _extract_pptx(dest)
    elif ext == ".xlsx":
        info = _extract_xlsx(dest)
    elif ext == ".csv":
        info = _extract_csv(dest)
    else:
        info = _extract_plain(dest)

    text = info["text"]
    char_count = len(text)
    is_chunked = False
    chunk_count = 0
    note = info["note"]

    if kind == "document" and info["status"] != "error" and char_count > settings.upload_direct_chars:
        chunk_count = uploads_index.index_file(file_id, clean_name, ext, text)
        is_chunked = chunk_count > 0
        chunk_msg = f"הקובץ ארוך ({char_count:,} תווים) ולכן חולק ל-{chunk_count} קטעים במאגר הווקטורי המקומי לשליפה חכמה לפי שאלה."
        note = f"{note} {chunk_msg}".strip()

    if ext == ".pptx" and info["status"] != "error":
        # Prepare the visual preview in the background so Lior can review how the slides look
        threading.Thread(target=ensure_pptx_preview, args=(stored_name,), daemon=True).start()

    return db.add_file(
        {
            "id": file_id,
            "name": clean_name,
            "stored_name": stored_name,
            "ext": ext,
            "mime": mime,
            "kind": kind,
            "size": len(data),
            "status": info["status"],
            "is_chunked": is_chunked,
            "chunk_count": chunk_count,
            "char_count": char_count,
            "ocr_used": info["ocr_used"],
            "note": note,
            "extracted_text": text,
            "extra_images": info["extra_images"],
            "allowed_agents": [],
        }
    )


def delete_upload(file_id: str) -> bool:
    full = db.get_file(file_id, include_text=False)
    if not full:
        return False
    uploads_index.remove_file(file_id)
    db.delete_file_record(file_id)
    preview = pptx_preview_path(full["stored_name"]).name
    for fname in [full["stored_name"], preview, *(full.get("extra_images") or [])]:
        p = settings.uploads_dir / fname
        try:
            if p.exists():
                p.unlink()
        except Exception as exc:
            log.warning("Could not unlink %s: %s", p, exc)
    return True
