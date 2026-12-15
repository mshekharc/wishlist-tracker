import builtins
import pathlib
import sys

import pytest

PROJECT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

@pytest.fixture
def tracker_env(tmp_path, monkeypatch):
    fake_env = tmp_path / ".env"
    fake_env.write_text(
        "KEEPA_API_KEY=test_key\n"
        "KEEPA_DOMAIN=10\n"
        "WISHLIST_ID=TEST_WISHLIST\n"
        "NTFY_TOPIC=test_topic\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    real_open = builtins.open

    def patched_open(file, *args, **kwargs):
        if pathlib.Path(file).name == ".env":
            return real_open(fake_env, *args, **kwargs)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", patched_open)
    for mod in ("fetch_keepa", "tracker"):
        sys.modules.pop(mod, None)
    import tracker

    monkeypatch.setattr(tracker, "HERE", tmp_path)
    monkeypatch.setattr(tracker.fetch_keepa, "HERE", tmp_path)
    return tracker, tmp_path
