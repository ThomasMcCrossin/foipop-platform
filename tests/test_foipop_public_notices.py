import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"))
import foipop_public_notices as notices


def test_unknown_tokens_and_extractor_prose_become_generic_notice():
    generic = notices.NOTICES["extraction_limit_unclassified"]
    assert notices.warning_text("No explicit chart title is visible within the slide image.") == generic
    assert notices.warning_text("SYNTHETIC_UNKNOWN_CODE") == generic


def test_known_codes_and_exact_host_copy_pass_through():
    text = notices.NOTICES["visual_check_needed"]
    assert notices.warning_text("visual_check_needed") == text
    assert notices.warning_text(text) == text
