import os
import sys
import tempfile
from pathlib import Path

# 必须在导入 app 之前指向独立测试库（config 在导入时定库路径）
_TMP = tempfile.mkdtemp(prefix="slotflash-test-")
os.environ["SLOTFLASH_DB"] = str(Path(_TMP) / "test.db")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import DB_PATH  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_if_empty  # noqa: E402


def reset_db() -> None:
    DB_PATH.unlink(missing_ok=True)
    seed_if_empty()


def new_client(**kwargs) -> TestClient:
    return TestClient(app, **kwargs)


@pytest.fixture()
def client():
    reset_db()
    with TestClient(app) as c:
        yield c
