from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.gpu_budget import LEDGER, cancel, load, setting, spent, start, stop, switch

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "usage.csv"
    path.write_text("started,ended,gpu,units,note\nx,y,L4,70.00,earlier\n", encoding="utf-8")
    return path


@pytest.fixture
def refused(tmp_path: Path) -> Path:
    return tmp_path / "refused"


def test_a_session_that_would_pass_the_limit_is_refused(ledger: Path, refused: Path) -> None:
    assert not start(ledger, "L4", 240, NOW, refused)
    assert spent(load(ledger)) == 70


def test_a_closed_session_costs_the_time_it_ran(ledger: Path, refused: Path) -> None:
    assert start(ledger, "L4", 180, NOW, refused)
    assert spent(load(ledger)) == pytest.approx(78.19)  # booked in full until it is closed
    assert not start(ledger, "L4", 10, NOW, refused)  # one at a time
    stop(ledger, NOW + timedelta(hours=1))
    assert spent(load(ledger)) == pytest.approx(72.73)


def test_a_start_that_colab_refused_costs_nothing(ledger: Path, refused: Path) -> None:
    assert start(ledger, "L4", 150, NOW, refused)
    cancel(ledger, NOW, refused)
    assert spent(load(ledger)) == 70
    cancel(ledger, NOW, refused)  # a closed session is never removed
    assert spent(load(ledger)) == 70


def test_no_new_try_for_an_hour_after_colab_had_no_gpu(ledger: Path, refused: Path) -> None:
    assert start(ledger, "L4", 30, NOW, refused)
    cancel(ledger, NOW, refused)
    assert not start(ledger, "T4", 30, NOW + timedelta(minutes=5), refused)  # another GPU is a retry too
    assert not start(ledger, "L4", 30, NOW + timedelta(minutes=59), refused)
    assert start(ledger, "L4", 30, NOW + timedelta(hours=1), refused)


def test_the_other_gpu_keeps_the_booking_and_a_second_refusal_starts_the_wait(
    ledger: Path, refused: Path
) -> None:
    with pytest.raises(ValueError, match="no open booking"):
        switch(ledger, "T4")
    assert start(ledger, "L4", 30, NOW, refused)
    switch(ledger, "T4")
    assert load(ledger)[-1]["gpu"] == "T4"
    assert spent(load(ledger)) == pytest.approx(71.36, abs=0.01)
    cancel(ledger, NOW, refused)
    assert spent(load(ledger)) == 70
    assert not start(ledger, "L4", 30, NOW + timedelta(minutes=5), refused)


def test_the_project_is_within_its_limit() -> None:
    assert spent(load(LEDGER)) <= setting("project_limit_units") == 80
