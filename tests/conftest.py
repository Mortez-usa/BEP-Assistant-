from pathlib import Path

import pytest

SAMPLES = Path(__file__).parent / "samples"


@pytest.fixture(scope="session", autouse=True)
def samples():
    if not (SAMPLES / "sample_bep.pdf").exists():
        from make_samples import make
        make(SAMPLES)
    return SAMPLES
