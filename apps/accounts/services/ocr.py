"""Fast, geometry-aware KTP OCR helpers for PaddleOCR 3.x."""

from __future__ import annotations

import difflib
import concurrent.futures
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)
_ocr = None
_ocr_lock = threading.Lock()
_predict_lock = threading.Lock()
_predict_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sipandu-ocr")
_mkldnn_warning_logged = False
_ocr_error = None

# Model B was measured on the supplied sample and is substantially faster
# than the medium baseline while reading the same NIK/name correctly.
DEFAULT_DET_MODEL = "PP-OCRv6_small_det"
DEFAULT_REC_MODEL = "PP-OCRv6_small_rec"
DEFAULT_LIMIT_SIDE = 960
DEFAULT_TIME_BUDGET = 30.0


class OCRTimeout(RuntimeError):
    """OCR exceeded the configured request budget."""


class OCRBusy(RuntimeError):
    """Another OCR request is currently using the predictor."""


class OCRWarmingUp(RuntimeError):
    """The predictor is being loaded by the warmup worker."""


def _env_int(name, default, minimum=1):
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _configure_paddlex_environment():
    os.environ.setdefault("PADDLE_PDX_EAGER_INIT", "False")
    os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "huggingface")
    os.environ.setdefault("PADDLE_PDX_CACHE_HOME", str(Path(__file__).resolve().parents[3] / "tmp" / "paddlex_cache"))
    if _mkldnn_setting() == "0":
        os.environ.setdefault("FLAGS_use_mkldnn", "0")


def _mkldnn_setting():
    value = os.getenv("OCR_ENABLE_MKLDNN", "auto").strip().lower()
    return value if value in {"auto", "1", "0"} else "auto"


def _build_ocr(enable_mkldnn):
    _configure_paddlex_environment()
    from paddleocr import PaddleOCR

    return PaddleOCR(
        text_detection_model_name=os.getenv("OCR_DET_MODEL", DEFAULT_DET_MODEL),
        text_recognition_model_name=os.getenv("OCR_REC_MODEL", DEFAULT_REC_MODEL),
        text_det_limit_type="max",
        text_det_limit_side_len=_env_int("OCR_DET_LIMIT_SIDE_LEN", DEFAULT_LIMIT_SIDE, minimum=64),
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        device="cpu",
        enable_mkldnn=enable_mkldnn,
        cpu_threads=_env_int("OCR_CPU_THREADS", min(os.cpu_count() or 1, 8), minimum=1),
    )


def _run_engine(engine, image_array):
    if hasattr(engine, "predict"):
        return list(engine.predict(image_array) or [])
    return engine.ocr(image_array, cls=True) or []


def _get_ocr():
    """Return the singleton predictor, probing oneDNN only once in auto mode."""
    global _ocr, _mkldnn_warning_logged
    if _ocr is not None:
        return _ocr
    with _ocr_lock:
        if _ocr is not None:
            return _ocr
        setting = _mkldnn_setting()
        if setting == "0":
            _ocr = _build_ocr(False)
            return _ocr
        if setting == "1":
            _ocr = _build_ocr(True)
            return _ocr
        try:
            candidate = _build_ocr(True)
            import numpy as np
            _run_engine(candidate, np.zeros((64, 128, 3), dtype=np.uint8))
            _ocr = candidate
        except Exception as exc:
            if not _mkldnn_warning_logged:
                logger.warning("PaddleOCR oneDNN probe failed; retrying disabled: %s", exc)
                _mkldnn_warning_logged = True
            _ocr = _build_ocr(False)
        return _ocr


def is_ocr_ready():
    return _ocr is not None


def ocr_status():
    """Return ready, warming, or unavailable without constructing a model."""
    if _ocr is not None:
        return "ready"
    if _ocr_error is not None:
        return "unavailable"
    try:
        import importlib.util
        if importlib.util.find_spec("paddleocr") is None:
            return "unavailable"
    except (ImportError, ModuleNotFoundError):
        return "unavailable"
    return "warming"


def warmup_ocr_engine():
    global _ocr_error
    try:
        return _get_ocr()
    except Exception as exc:
        _ocr_error = exc
        raise


def _json_value(value):
    if callable(value):
        value = value()
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _normalise_box(box):
    """Convert Paddle boxes (polygon or l,t,r,b) to l,t,r,b."""
    if box is None:
        return None
    try:
        if hasattr(box, "tolist"):
            box = box.tolist()
        if len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            return list(map(float, box))
        points = []
        for point in box:
            if hasattr(point, "tolist"):
                point = point.tolist()
            if len(point) >= 2:
                points.append((float(point[0]), float(point[1])))
        if points:
            return [min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)]
    except (TypeError, ValueError, IndexError):
        return None
    return None


def _collect(value, records=None):
    """Collect PaddleOCR v2/v3 results as ``[{text, box}]`` records."""
    records = records if records is not None else []
    value = _json_value(value)
    if isinstance(value, dict):
        nested = value.get("res") if isinstance(value.get("res"), dict) else value
        rec_texts = nested.get("rec_texts")
        rec_boxes = nested.get("rec_boxes")
        if rec_boxes is None:
            rec_boxes = nested.get("dt_polys")
        if rec_texts is not None and not isinstance(rec_texts, (str, bytes)) and hasattr(rec_texts, "__len__"):
            for index, text in enumerate(rec_texts):
                text = str(text or "").strip()
                if text:
                    try:
                        box = rec_boxes[index] if rec_boxes is not None and index < len(rec_boxes) else None
                    except (TypeError, IndexError):
                        box = None
                    records.append({"text": text, "box": _normalise_box(box)})
            return records
        for key, item in value.items():
            if key not in {"rec_texts", "rec_boxes", "dt_polys", "res"}:
                _collect(item, records)
        if nested is not value:
            _collect(nested, records)
    elif isinstance(value, (list, tuple)):
        if len(value) == 2 and isinstance(value[1], (list, tuple)) and value[1] and isinstance(value[1][0], str):
            records.append({"text": value[1][0].strip(), "box": _normalise_box(value[0])})
        else:
            for item in value:
                _collect(item, records)
    return records


def _read_text(engine, image_array):
    records = []
    for result in _run_engine(engine, image_array):
        _collect(getattr(result, "json", result), records)
    return records


def _predict_with_budget(engine, image_array, remaining):
    """Run predict in a single worker so the HTTP request can honor its deadline."""
    if not _predict_lock.acquire(timeout=max(0.01, min(3.0, remaining))):
        raise OCRBusy("OCR predictor is busy")
    future = _predict_executor.submit(_read_text, engine, image_array)
    try:
        return future.result(timeout=max(0.01, remaining))
    except concurrent.futures.TimeoutError as exc:
        raise OCRTimeout("OCR time budget exceeded") from exc
    finally:
        if future.done():
            _predict_lock.release()
        else:
            future.add_done_callback(lambda _future: _predict_lock.release())


def _normalise_text(text):
    return re.sub(r"\s+", " ", str(text)).strip()


def _edit_distance(left, right):
    if abs(len(left) - len(right)) > 1:
        return 2
    previous = list(range(len(right) + 1))
    for i, char_left in enumerate(left, 1):
        current = [i]
        for j, char_right in enumerate(right, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (char_left != char_right)))
        previous = current
    return previous[-1]


def _label_key(value):
    return re.sub(r"[^A-Z0-9]", "", _normalise_text(value).upper()).replace("1", "I")


def _is_label(value, target=None):
    key = _label_key(value)
    if target == "NIK":
        return _edit_distance(key, "NIK") <= 1
    labels = {"NAMA", "TEMPATTGLLAHIR", "JENISKELAMIN", "ALAMAT", "RTRW", "KELDESA", "KECAMATAN", "AGAMA", "STATUSPERKAWINAN", "PEKERJAAN", "KEWARGANEGARAAN", "BERLAKUHINGGA", "GOLDARAH"}
    return key in labels or any(difflib.SequenceMatcher(None, key, label).ratio() >= 0.8 for label in labels)


@dataclass
class _Line:
    records: list
    top: float
    bottom: float


def _make_lines(records):
    usable, heights = [], []
    for index, record in enumerate(records):
        box = record.get("box")
        if not box:
            box = [0, index * 40, 1000, index * 40 + 30]
            record = {**record, "box": box, "_synthetic_box": True}
        heights.append(max(1.0, box[3] - box[1]))
        usable.append(record)
    if not usable:
        return []
    heights.sort()
    threshold = 0.6 * heights[len(heights) // 2]
    lines = []
    for record in sorted(usable, key=lambda item: ((item["box"][1] + item["box"][3]) / 2, item["box"][0])):
        box = record["box"]
        center_y = (box[1] + box[3]) / 2
        match = next((line for line in reversed(lines) if abs(center_y - (line.top + line.bottom) / 2) <= threshold), None)
        if match is None:
            lines.append(_Line([record], box[1], box[3]))
        else:
            match.records.append(record)
            match.top = min(match.top, box[1])
            match.bottom = max(match.bottom, box[3])
    for line in lines:
        line.records.sort(key=lambda item: item["box"][0])
    return sorted(lines, key=lambda line: (line.top + line.bottom) / 2)


def _numeric_value(text):
    translated = _normalise_text(text).upper().translate(str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "|": "1", "B": "8", "S": "5", "Z": "2"}))
    digits = re.sub(r"[^0-9]", "", translated)
    return digits if len(digits) == 16 else ""


def _find_nik(records):
    lines = _make_lines(records)
    for line_index, line in enumerate(lines):
        for index, record in enumerate(line.records):
            if not _is_label(record["text"], "NIK"):
                continue
            same = re.sub(r"^.*?N[I1L|]K\s*[:.]?", "", record["text"], flags=re.IGNORECASE)
            value = _numeric_value(" ".join([same] + [item["text"] for item in line.records[index + 1:]]))
            if value:
                return value
            if line_index + 1 < len(lines):
                next_line = lines[line_index + 1]
                height = record["box"][3] - record["box"][1]
                right = [item["text"] for item in next_line.records if item["box"][0] >= record["box"][2] - 1.5 * height]
                value = _numeric_value(" ".join(right))
                if value:
                    return value
                # Some mobile captures split a long NIK into two OCR boxes
                # or two adjacent lines.  Keep this fallback bounded and stop
                # at the next field label so dates/addresses cannot join it.
                continuation = []
                for following in lines[line_index + 1:]:
                    for item in following.records:
                        if _label_key(item["text"]) == "NAMA":
                            break
                        continuation.append(item["text"])
                    candidate = _numeric_value(" ".join(continuation))
                    if candidate:
                        return candidate
    for record in records:
        value = _numeric_value(re.sub(r"^.*?N[I1L|]K\s*[:.]?", "", record["text"], flags=re.IGNORECASE))
        if value:
            return value
    return ""


NAME_LABELS = {"NAMA", "NIK", "TEMPAT/TGL LAHIR", "TEMPAT/TGI LAHIR", "JENIS KELAMIN", "ALAMAT", "RT/RW", "KEL/DESA", "KECAMATAN", "AGAMA", "GOL. DARAH", "STATUS PERKAWINAN", "PEKERJAAN", "KEWARGANEGARAAN", "BERLAKU HINGGA", "LAKI-LAKI", "PEREMPUAN"}


def _clean_name(value):
    value = re.sub(r"^[:.\-\s]+|[:.\-\s]+$", "", _normalise_text(value)).upper()
    value = re.sub(r"[^A-Z .,\'\-]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    if not 3 <= len(value) <= 60 or len(re.findall(r"[A-Z]", value)) < 3:
        return ""
    if len(re.findall(r"\d", value)) >= 2:
        return ""
    if _is_label(value) or any(difflib.SequenceMatcher(None, value, label).ratio() >= 0.8 for label in NAME_LABELS):
        return ""
    return value


def _find_name(records):
    lines = _make_lines(records)
    for line_index, line in enumerate(lines):
        for index, record in enumerate(line.records):
            if not re.match(r"^\s*NAMA\b", record["text"], flags=re.IGNORECASE) and _edit_distance(_label_key(record["text"]), "NAMA") > 1:
                continue
            same_text = re.sub(r"^.*?NAMA\s*[:.]?", "", record["text"], flags=re.IGNORECASE)
            found = _clean_name(same_text)
            if found:
                return found
            for item in line.records[index + 1:]:
                found = _clean_name(item["text"])
                if found:
                    return found
            if line_index + 1 < len(lines):
                value_line = lines[line_index + 1]
                height = record["box"][3] - record["box"][1]
                for item in value_line.records:
                    if item.get("_synthetic_box") or item["box"][0] >= record["box"][2] - 1.5 * height:
                        found = _clean_name(item["text"])
                        if found:
                            return found
    return ""


def _nik_plausible(nik):
    if len(nik) != 16 or not nik.isdigit():
        return False
    day, month = int(nik[6:8]), int(nik[8:10])
    return (1 <= day <= 31 or 41 <= day <= 71) and 1 <= month <= 12


def parse_ocr_fields(texts_or_records, boxes=None):
    """Parse fields from fixture-friendly text/box arrays or collected records."""
    if texts_or_records and isinstance(texts_or_records[0], dict):
        records = texts_or_records
    else:
        texts = list(texts_or_records or [])
        records = [{"text": str(text), "box": _normalise_box(boxes[index]) if boxes and index < len(boxes) else None} for index, text in enumerate(texts)]
    nik, name = _find_nik(records), _find_name(records)
    raw_text = list(dict.fromkeys(_normalise_text(record["text"]) for record in records if _normalise_text(record["text"])))
    missing = [field for field, value in (("nik", nik), ("name", name)) if not value]
    return {"ok": bool(nik or name), "nik": nik, "name": name, "nik_plausible": _nik_plausible(nik), "missing": missing, "code": "ok" if not missing else ("partial" if len(missing) == 1 else ("no_text" if not raw_text else "fields_not_found")), "raw_text": raw_text}


def _to_bgr(image, max_side):
    import numpy as np
    from PIL import Image
    image = image.convert("RGB")
    width, height = image.size
    scale = min(1.0, max_side / max(width, height))
    if scale < 1:
        image = image.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.LANCZOS)
    rgb = np.asarray(image)
    return np.ascontiguousarray(rgb[:, :, ::-1])


def _enhanced_top(image, max_side):
    import cv2
    from PIL import Image
    top = image.crop((0, 0, image.width, round(image.height * 0.72))).convert("RGB")
    lab = cv2.cvtColor(_to_bgr(top, max_side), cv2.COLOR_BGR2LAB)
    light, a_channel, b_channel = cv2.split(lab)
    light = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(light)
    enhanced = cv2.cvtColor(cv2.merge((light, a_channel, b_channel)), cv2.COLOR_LAB2RGB)
    return _to_bgr(Image.fromarray(enhanced), max_side)


def extract_ktp_fields(uploaded_image, *, engine=None, time_budget=None, metrics=None):
    """Run at most two bounded OCR passes and return parsed partial results."""
    from PIL import Image, ImageOps
    started = time.perf_counter()
    time_budget = float(time_budget or os.getenv("OCR_TIME_BUDGET_SECONDS", DEFAULT_TIME_BUDGET))
    uploaded_image.seek(0)
    image = ImageOps.exif_transpose(Image.open(uploaded_image)).convert("RGB")
    max_side = _env_int("OCR_IMAGE_MAX_SIDE", 1280, minimum=256)
    preprocess_started = time.perf_counter()
    prepared = _to_bgr(image, max_side)
    preprocess_seconds = time.perf_counter() - preprocess_started
    predictor = engine or _get_ocr()
    parsed = parse_ocr_fields([])
    all_text, pass_times = [], []
    for array in (prepared, _enhanced_top(image, max_side)):
        if time.perf_counter() - started >= time_budget:
            raise OCRTimeout("OCR time budget exceeded")
        pass_started = time.perf_counter()
        records = _predict_with_budget(predictor, array, time_budget - (time.perf_counter() - started))
        pass_times.append(time.perf_counter() - pass_started)
        parse_started = time.perf_counter()
        current = parse_ocr_fields(records)
        parse_seconds = time.perf_counter() - parse_started
        all_text.extend(current["raw_text"])
        if current["nik"] and not parsed["nik"]:
            parsed["nik"] = current["nik"]
            parsed["nik_plausible"] = current["nik_plausible"]
        if current["name"] and not parsed["name"]:
            parsed["name"] = current["name"]
        if parsed["nik"] and parsed["name"]:
            break
    result = dict(parsed)
    result["raw_text"] = list(dict.fromkeys(all_text))
    result["ok"] = bool(result["nik"] or result["name"])
    result["missing"] = [field for field, value in (("nik", result["nik"]), ("name", result["name"])) if not value]
    result["code"] = "ok" if not result["missing"] else ("partial" if len(result["missing"]) == 1 else ("no_text" if not result["raw_text"] else "fields_not_found"))
    result["elapsed_seconds"] = time.perf_counter() - started
    result["pass_times"] = pass_times
    if metrics is not None:
        metrics.update({"preprocess_seconds": preprocess_seconds, "pass_times": pass_times, "parse_seconds": parse_seconds, "total_seconds": result["elapsed_seconds"]})
    return result
