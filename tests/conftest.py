import pytest

from gira_mcp.config import Config
from tests.fake_x1 import PASSWORD, USER, FakeX1


@pytest.fixture
def x1_v3(tmp_path):
    x = FakeX1(tmp_path, 3); yield x; x.stop()


@pytest.fixture
def x1_v2(tmp_path):
    x = FakeX1(tmp_path, 2); yield x; x.stop()


def make_cfg(x1, tmp_path, **kw) -> Config:
    base = dict(host="127.0.0.1", port=x1.port, username=USER, password=PASSWORD, timeout=5,
                ca_file=str(tmp_path / "x1.pem"))
    return Config(**{**base, **kw})
