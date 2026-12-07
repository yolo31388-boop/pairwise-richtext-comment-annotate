import pytest
import fullstack.rtcomment as mod

CASES = [
    ("rtc_char_range", (1,)),
    ("rtc_thread_highlight", (1,)),
    ("rtc_version_correct", (1,)),
    ("rtc_delete_cascade", (1,)),
    ("rtc_multi_order", (1,)),
    ("rtc_sidebar_follow", (1,)),
    ("load_rtcomment", (1,)),
    ("build_rtcomment", (1,)),
    ("render_rtcomment", (1,)),
    ("validate_rtcomment", (1,)),
    ("metrics_rtcomment", (1,)),
    ("audit_rtcomment", (1,)),
    ("fallback_rtcomment", (1,)),
    ("determinism_rtcomment", (1,)),
    ("replay_rtcomment", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
