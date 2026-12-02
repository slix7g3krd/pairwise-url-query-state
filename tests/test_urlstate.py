import pytest
import fullstack.urlstate as mod

CASES = [
    ("uqs_history_merge", (1,)),
    ("uqs_canonical_encode", (1,)),
    ("uqs_cache_key", (1,)),
    ("uqs_diff_apply", (1,)),
    ("uqs_empty_default", (1,)),
    ("uqs_scroll_restore", (1,)),
    ("load_urlstate", (1,)),
    ("build_urlstate", (1,)),
    ("render_urlstate", (1,)),
    ("validate_urlstate", (1,)),
    ("metrics_urlstate", (1,)),
    ("audit_urlstate", (1,)),
    ("fallback_urlstate", (1,)),
    ("determinism_urlstate", (1,)),
    ("replay_urlstate", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
