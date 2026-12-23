"""Host-authored extraction notices. The JSON vocabulary is shared with TypeScript."""
import json
from pathlib import Path

NOTICE_PATH = Path(__file__).resolve().parents[1] / "record-artifacts/public-notices.json"
NOTICES = json.loads(NOTICE_PATH.read_text(encoding="utf-8"))
NO_WARNING = {"none", "no_warning", "warning_free"}


HOST_COPY = frozenset(NOTICES.values())


def warning_text(code):
    # Exact host notices in historical sealed artifacts pass through; unknown tokens
    # or extractor-authored prose never reach a reader (shared rule with TypeScript).
    if code in NOTICES:
        return NOTICES[code]
    return code if code in HOST_COPY else NOTICES["extraction_limit_unclassified"]


def warning_codes(values):
    values = values if isinstance(values, list) else [values]
    return sorted({v if isinstance(v, str) and v in NOTICES else "extraction_limit_unclassified"
                   for v in values if v is not None and v != "" and (not isinstance(v, str) or v not in NO_WARNING)})


def warning_search_text(values):
    """Both stable filter codes and their notices are searchable."""
    return [text for code in values for text in dict.fromkeys((code, warning_text(code)))]


def typed_warning_codes(value, kind):
    """Classify limitations by field, never by publishing/paraphrasing model prose."""
    codes = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if child and key in {"quality_limits", "unreadable"}:
                codes.add({"table": "table_partially_transcribed", "chart": "chart_partially_transcribed"}.get(kind, "visual_check_needed"))
            if child and key in {"notes", "annotations", "visible_values", "uncertainties", "public_warning"}:
                codes.add("visual_check_needed")
            if (key in {"is_estimated", "estimated"} and child) or (key == "values_are_exact" and child is False):
                codes.add("chart_values_estimated")
            if key.endswith("_json") and isinstance(child, str):
                try:
                    child = json.loads(child)
                except ValueError:
                    codes.add("visual_check_needed")
            codes.update(typed_warning_codes(child, kind))
    elif isinstance(value, list):
        for child in value:
            codes.update(typed_warning_codes(child, kind))
    return sorted(codes)
