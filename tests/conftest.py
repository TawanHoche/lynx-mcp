import pytest
from fake_lynx import FakeLynx

from lynx_mcp.client import LynxClient
from lynx_mcp.session import LynxSession


@pytest.fixture
def lynx():
    fake = FakeLynx()
    yield fake
    fake.close()


@pytest.fixture
def session(lynx):
    return LynxSession(LynxClient(lynx.discovery))
