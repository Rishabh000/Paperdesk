import json
from collections import Counter
from types import SimpleNamespace

import pytest

from evals import calibration as c


def fake_data():
    source = {key: [{"user": key, "assistant": "demo", "evidence": []}]
              for key, _ in c.scenarios()}
    replies = {key: "generated" for key in c.SAMPLE}
    return c.dataset(source, replies)


def test_blind_partition_and_no_answer_leak(tmp_path):
    rows = fake_data()
    assert Counter((r["source"], r["split"]) for r in rows) == {
        ("gemini", "tune"): 15, ("gemini", "holdout"): 10,
        ("demo", "tune"): 30, ("demo", "holdout"): 20,
        ("constructed", "tune"): 15, ("constructed", "holdout"): 10,
    }
    source = [{"user": "question", "assistant": "secret", "evidence": ["observation"]}]
    assert c.evidence(source) == [{"user": "question", "evidence": ["observation"]}]
    page = tmp_path / "review.html"
    c.prepare(rows, page)
    embedded = json.loads(page.read_text().split("const rows=")[1].split(";\n")[0])
    assert all(set(r) == {"id", "conversation"} for r in embedded)


async def test_judge_sees_only_conversation_and_cache_resumes(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "ROOT", tmp_path)
    seen = []

    async def client():
        return SimpleNamespace(pricing=SimpleNamespace(model="judge")), None

    async def invoke(budget, model, instruction, conversation, key):
        seen.append(conversation)
        assert instruction == c.JUDGE
        return '{"score": 80}'

    monkeypatch.setattr(c, "client", client)
    monkeypatch.setattr(c, "invoke", invoke)
    rows = fake_data()
    await c.score_rows(rows[:1])
    result = await c.score_rows(rows[:2])
    assert seen == [r["conversation"] for r in rows[:2]]
    assert len(result["scores"]) == 2


def test_report_validates_frozen_data(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "ROOT", tmp_path)
    rows = fake_data()
    c.save(tmp_path / "dataset.json", {"generator": "gen", "rows": rows, "rubric": c.digest(c.RUBRIC)})
    labels = {r["id"]: int(i % 2) for i, r in enumerate(rows)}
    scores = {key: 95 if v else 5 for key, v in labels.items()}
    c.save(tmp_path / "scores.json", {"model": "judge", "dataset": c.digest(rows),
                                      "prompt": c.digest(c.JUDGE), "scores": scores})
    c.save(tmp_path / "test.json", labels)
    c.report(tmp_path / "test.json")
    report = c.load(tmp_path / "report.json")
    assert report["holdout_correct"] == 40 and report["held_out_by_source"]["gemini"]["n"] == 10
    rows[0]["conversation"][-1]["assistant"] = "revised"
    c.save(tmp_path / "dataset.json", {"rows": rows, "rubric": c.digest(c.RUBRIC)})
    with pytest.raises(ValueError, match="Content changed"):
        c.read_rows()


@pytest.mark.parametrize("value", ["true", "101", "-1", '"50"'])
def test_invalid_score(value):
    with pytest.raises(ValueError):
        c.parse_score('{"score":' + value + '}')


def test_edited_or_incomplete_human_export_is_rejected():
    rows = fake_data()
    ids = [r["id"] for r in rows]
    scores = {k: 70 for k in ids}
    human = {k: i % 2 for i, k in enumerate(ids)}
    human.pop(ids[-1])
    with pytest.raises(ValueError, match="missing or stale"):
        c.calibrate(rows, human, scores)
    human["wrong-dataset"] = 1
    with pytest.raises(ValueError, match="missing or stale"):
        c.calibrate(rows, human, scores)


def test_cross_ticker_final_evidence_is_excluded():
    source = {key: [{"user": key, "assistant": "demo", "evidence": []}]
              for key, _ in c.scenarios()}
    source["switch-symbol/QNTA"].append({"user": "new ticker", "assistant": "GRNF"})
    rows = c.dataset(source, {})
    assert all("GRNF" not in json.dumps(r["conversation"]) for r in rows if r["split"] == "tune")


async def test_collect_resume_and_freeze(tmp_path, monkeypatch):
    source = {key: [{"user": key, "assistant": "demo", "evidence": []}]
              for key, _ in c.scenarios()}
    c.save(tmp_path / "source.json", source)
    monkeypatch.setattr(c, "ROOT", tmp_path)
    seen = []

    async def client():
        return SimpleNamespace(pricing=SimpleNamespace(model="generator")), None

    async def invoke(budget, model, instruction, conversation, key):
        assert "assistant" not in conversation[-1]
        seen.append(key)
        return "model response"

    monkeypatch.setattr(c, "client", client)
    monkeypatch.setattr(c, "invoke", invoke)
    await c.collect()
    await c.collect()
    assert len(seen) == len(set(seen)) == 25
    c.freeze()
    assert len(c.read_rows()) == 100
    with pytest.raises(ValueError, match="already frozen"):
        await c.collect()
