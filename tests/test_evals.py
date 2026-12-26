import json

import pytest

from evals.review import calibrate, examples, judge
from evals.run import BASELINE, compare, evaluate, table
from evals.scenarios import scenarios
from evals.tapes import TAPE


def test_gate_rejects_regression_removal_and_tape_drift():
    baseline = json.loads(BASELINE.read_text())
    assert BASELINE.with_suffix(".md").read_text() == table(baseline)
    cases = baseline["cases"].copy()
    cases[next(iter(cases))] = False
    with pytest.raises(ValueError, match="regressions"):
        compare(dict(baseline, cases=cases), baseline)
    cases.popitem()
    with pytest.raises(ValueError, match="IDs"):
        compare(dict(baseline, cases=cases), baseline)
    with pytest.raises(ValueError, match="tape"):
        compare(dict(baseline, suite="changed"), baseline)


async def test_incorrect_or_missing_tool_data_fail_without_fallback():
    turns = dict(scenarios())["daily-change/NVLX"]
    tape = json.loads(TAPE.read_text())
    tape["quote:NVLX"]["price"] = 0
    with pytest.raises(ValueError, match="142.35"):
        await evaluate(turns, tape, [])
    with pytest.raises(ValueError, match="quote:NVLX"):
        await evaluate(turns, {}, [])


def test_calibration_is_blind_to_holdout_labels_and_fails_on_missing_data():
    rows = examples({key: [{"user": key, "assistant": "sample"}] for key, _ in scenarios()})
    tune = [r["id"] for r in rows if r["split"] == "tune"]
    held = [r["id"] for r in rows if r["split"] == "holdout"]
    labels = {k: i % 2 for i, k in enumerate(tune + held)}
    scores = {k: 70 + v for k, v in labels.items()}
    first = calibrate(rows, labels, scores)
    assert first["threshold"] == 71 and first["holdout_agreement"] == 1
    for key in held:
        labels[key] = 1 - labels[key]
    second = calibrate(rows, labels, scores)
    assert second["threshold"] == 71 and second["holdout_agreement"] == 0
    labels.popitem()
    with pytest.raises(ValueError, match="missing"):
        calibrate(rows, labels, scores)


async def test_judge_uses_only_conversation_and_resumes(monkeypatch, tmp_path):
    from langchain_core.messages import AIMessage

    class FakeJudge:
        calls = 0

        async def ainvoke(self, messages):
            self.calls += 1
            assert json.loads(messages[1].text) == [{"assistant": "sample"}]
            return AIMessage('{"score": 42}')

    client = FakeJudge()
    monkeypatch.setattr("langchain.chat_models.init_chat_model", lambda *a, **k: client)
    path = tmp_path / "scores.json"
    rows = [{"id": "abc", "split": "holdout", "conversation": [{"assistant": "sample"}]}]
    await judge(rows, "fake", path)
    await judge(rows, "fake", path)
    assert client.calls == 1
    assert json.loads(path.read_text())["scores"] == {"abc": 42}


def test_eval_cli_modes():
    import subprocess
    import sys

    command = [sys.executable, "-m", "evals.run", "--mode"]
    offline = subprocess.run([*command, "offline", "--help"], capture_output=True, text=True)
    assert offline.returncode == 0 and "--mode {offline,demo}" in offline.stdout
    invalid = subprocess.run([*command, "demo", "--update-baseline"], capture_output=True, text=True)
    assert invalid.returncode == 2 and "requires --mode offline" in invalid.stderr


def test_quote_evidence_checks_extra_claims():
    from evals.run import check_quote_evidence
    quote = json.loads(TAPE.read_text())["quote:HRBR"]
    check_quote_evidence("HRBR $38.12 (-0.28 USD, -0.73%). Range $37.85–38.66.", quote)
    for extra in ("Range $38.56–38.66", "Market closed", "closing at $38.12"):
        with pytest.raises(ValueError, match="unsupported"):
            check_quote_evidence("HRBR $38.12. " + extra, quote)
