import os
import sys
from pathlib import Path

import pytest

os.environ["FAKE_CLAUDE"] = "1"
os.environ["NO_TICK"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    from app import config, db
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    # Resume tests append to the taxonomy: never touch the real data/taxonomy.yaml.
    tax = tmp_path / "taxonomy.yaml"
    tax.write_text((config.ROOT / "data" / "taxonomy.yaml").read_text())
    monkeypatch.setattr(config, "TAXONOMY_PATH", tax)
    monkeypatch.setattr(config, "TAXONOMY_LOCAL_PATH", tmp_path / "taxonomy.local.yaml")
    db.init_db()
    yield


@pytest.fixture
def sent(monkeypatch):
    """Capture emails instead of sending."""
    from app import mailer
    box = []
    monkeypatch.setattr(mailer, "send", lambda subject, text, html=None: box.append(subject))
    return box


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    from app import materials
    monkeypatch.setattr(materials, "verify_url", lambda url: url.startswith("https://"))
