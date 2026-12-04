from pathlib import Path

import pytest

SAMPLES = Path(__file__).parent / "samples"


@pytest.fixture(scope="session", autouse=True)
def samples():
    if not (SAMPLES / "sample_bep.pdf").exists():
        from make_samples import make
        make(SAMPLES)
    return SAMPLES


@pytest.fixture(autouse=True)
def _no_background_update_check(monkeypatch):
    monkeypatch.setenv("BEP_ASSISTANT_NO_UPDATE_CHECK", "1")


@pytest.fixture(autouse=True)
def _plenty_of_disk_space(monkeypatch):
    """Tests must not depend on how full the test machine's drive is (the disk check has its own test)."""
    import collections
    from bep_assistant import downloader
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(downloader.shutil, "disk_usage", lambda p: usage(2e12, 1e12, 1e12))
