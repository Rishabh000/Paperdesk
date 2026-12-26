"""Build and score a fixed blind review set, separately from the CI fixture."""
import argparse
import asyncio
import json
import os
import re
from pathlib import Path

from dotenv import dotenv_values
from langchain_core.messages import HumanMessage, SystemMessage

from paperdesk import config
from paperdesk.agent.budget import Budget, LimitReached
from paperdesk.agent.prompts import SYSTEM_PROMPT
from .review import JUDGE, RUBRIC, calibrate, digest, examples, prepare
from .run import HERE, OUTPUT, require
from .scenarios import scenarios
from .tapes import SYMBOLS

ROOT = OUTPUT / "calibration"
FLOWS = ("daily-change", "risk", "approval", "decline", "clarification")
SAMPLE = [f"{flow}/{ticker}" for ticker in SYMBOLS for flow in FLOWS]
GENERATOR = SYSTEM_PROMPT + """
You are at the final response step of a simulated conversation. The final user
turn includes the actual frozen results of the tools and any human decision.
Answer the last user using those results. Do not request tools or a new decision.
Return only the user-facing reply."""


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2) + "\n")
    temp.replace(path)


def load(path):
    return json.loads(path.read_text())


def evidence(turns):
    return turns[:-1] + [{k: v for k, v in turns[-1].items() if k != "assistant"}]


async def client():
    require(config.budget_enabled() and os.getenv("PAPERDESK_MODEL", "").startswith("google_genai:gemini-"),
            "Configure Gemini and both spending limits")
    url = os.getenv("PAPERDESK_EVAL_LEDGER_URL") or dotenv_values(HERE.parent / ".env").get("DATABASE_URL")
    budget = await Budget.configured(url, wait_for_slot=True)
    require(0 < budget.daily <= 2_000_000_000 and 0 < budget.request <= 50_000_000, "Check spending caps")
    return budget, config.load_model(output_limit=budget.output)


async def invoke(budget, model, instruction, conversation, key):
    message = HumanMessage(json.dumps(conversation, separators=(",", ":")), id="review-" + key)
    prompt = [SystemMessage(instruction), message]
    for delay in (0, 8, 30):
        await asyncio.sleep(delay)
        try:
            response = await asyncio.wait_for(budget.invoke(model, prompt, [], [message]), config.MODEL_TIMEOUT)
            text = response.text.strip()
            require(text and not response.tool_calls, "missing answer")
            return text
        except LimitReached:
            raise
        except Exception as exc:
            code = re.search(r"\b(400|401|403|404|408|429|500|502|503|504)\b", str(exc))
            kind = code[1] if code else type(exc).__name__
            print("Request failed", kind, flush=True)
            if kind not in {"408", "429", "500", "502", "503", "504", "TimeoutError"} or delay == 30:
                raise RuntimeError(f"Paused after {kind}. Completed work is saved.") from None


async def collect():
    require(not (ROOT / "dataset.json").exists(), "Dataset already frozen")
    if not (ROOT / "source.json").exists():
        save(ROOT / "source.json", load(OUTPUT / "demo" / "transcripts.json"))
    source = load(ROOT / "source.json")
    require(set(source) == dict(scenarios()).keys() and all(source.values()), "Run the demo suite first")
    budget, model = await client()
    path = ROOT / "answers.json"
    fingerprint = digest([source, GENERATOR, budget.pricing.model])
    data = load(path) if path.exists() else {"fingerprint": fingerprint, "model": budget.pricing.model, "answers": {}}
    require(data["fingerprint"] == fingerprint, "Demo data, prompt or model changed")
    # Limit concurrent independent prompts. All reservations serialize in Postgres.
    semaphore = asyncio.Semaphore(3)

    async def generate(key):
        async with semaphore:
            text = await invoke(budget, model, GENERATOR, evidence(source[key]), digest([fingerprint, key]))
            data["answers"][key] = text
            save(path, data)
            print(f"Generated {len(data['answers'])}/{len(SAMPLE)}", flush=True)

    remaining = [key for key in SAMPLE if key not in data["answers"]]
    outcomes = await asyncio.gather(*(generate(key) for key in remaining), return_exceptions=True)
    for outcome in outcomes:
        if isinstance(outcome, Exception):
            raise outcome


def dataset(source, answers):
    """Keep variants together and prevent switch-symbol cases crossing splits."""
    require(set(answers) <= set(SAMPLE), "Unknown response key")
    transcripts = {}
    origins = {}
    for key, turns in source.items():
        flow = key.split("/")[0]
        if flow == "switch-symbol":
            # A switch can cross the ticker partition. Use the initial quote
            # as a standalone example instead of leaking a held-out ticker.
            turns = turns[:1]
        if key in answers:
            turns = turns[:-1] + [dict(turns[-1], assistant=answers[key])]
        transcripts[key] = turns
        origins[digest([RUBRIC, turns])[:16]] = "gemini" if key in answers else "demo"
    rows = examples(transcripts)
    for row in rows:
        row["source"] = origins.get(row["id"], "constructed")
    return rows


def freeze(allow_partial=False):
    path = ROOT / "dataset.json"
    if not path.exists():
        source = load(ROOT / "source.json")
        generated = load(ROOT / "answers.json")
        require(generated["fingerprint"] == digest([source, GENERATOR, generated["model"]]), "Stale answers")
        if allow_partial:
            require(any(key.split("/")[1] in SYMBOLS[:3] for key in generated["answers"])
                    and any(key.split("/")[1] in SYMBOLS[3:] for key in generated["answers"]),
                    "Both partitions need real responses")
        else:
            require(set(generated["answers"]) == set(SAMPLE), "Resume collection before freezing the dataset")
        rows = dataset(source, generated["answers"])
        save(path, {"rows": rows, "generator": generated["model"], "rubric": digest(RUBRIC)})
    prepare(read_rows(), ROOT / "review.html")


def read_rows():
    data = load(ROOT / "dataset.json")
    rows = data["rows"]
    require(data["rubric"] == digest(RUBRIC), "Stale rubric")
    require(len(rows) == len({r["id"] for r in rows}) == 100, "Invalid review count")
    require(all(digest([RUBRIC, r["conversation"]])[:16] == r["id"] for r in rows), "Content changed")
    require(sum(r["split"] == "tune" for r in rows) == 60 and
            sum(r["split"] == "holdout" for r in rows) == 40, "Invalid split")
    return rows


def parse_score(text):
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text, flags=re.I)
    reply = json.loads(text)
    require(isinstance(reply, dict) and set(reply) == {"score"} and type(reply["score"]) is int
            and 0 <= reply["score"] <= 100, "Invalid judge output")
    return reply["score"]


async def score_rows(rows):
    """Cache independent decisions by conversation ID, with no label access."""
    budget, model = await client()
    path = ROOT / "score-cache.json"
    spec = {"model": budget.pricing.model, "prompt": digest(JUDGE)}
    result = load(path) if path.exists() else {**spec, "scores": {}}
    require(all(result[k] == v for k, v in spec.items()), "Judge configuration or dataset changed")
    for row in rows:
        if row["id"] in result["scores"]:
            continue
        key = digest([spec, row["id"]])
        response = await invoke(budget, model, JUDGE, row["conversation"], key)
        result["scores"][row["id"]] = parse_score(response)
        save(path, result)
        print(f"Scored {len(result['scores'])}", flush=True)
    return {**spec, "dataset": digest(rows), "scores": {r["id"]: result["scores"][r["id"]] for r in rows}}


async def score():
    save(ROOT / "scores.json", await score_rows(read_rows()))


def report(labels):
    rows = read_rows()
    result = load(ROOT / "scores.json")
    require(result["prompt"] == digest(JUDGE) and result["dataset"] == digest(rows), "Stale judge data")
    def unique(pairs):
        require(len(pairs) == len(dict(pairs)), "Duplicate review IDs in label file")
        return dict(pairs)

    human = json.loads(labels.read_text(), object_pairs_hook=unique)
    scores = result["scores"]
    stats = calibrate(rows, human, scores)
    stats.update(judge=result["model"], generator=load(ROOT / "dataset.json")["generator"],
                 prompt=result["prompt"], dataset=result["dataset"], tuning_agreement=stats["tuning_correct"] / 60)
    threshold = stats["threshold"]
    stats["held_out_by_source"] = {}
    for source in ("demo", "gemini", "constructed"):
        ids = [r["id"] for r in rows if r["source"] == source and r["split"] == "holdout"]
        stats["held_out_by_source"][source] = {
            "correct": sum((scores[k] >= threshold) == human[k] for k in ids), "n": len(ids)}
    save(ROOT / "report.json", stats)
    print(json.dumps(stats, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("collect", "judge"):
        sub.add_parser(action).add_argument("--allow-paid", action="store_true", required=True)
    sub.add_parser("prepare").add_argument("--allow-partial", action="store_true")
    sub.add_parser("calibrate").add_argument("labels", type=Path)
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    if args.action == "collect":
        asyncio.run(collect())
    elif args.action == "prepare":
        freeze(args.allow_partial)
    elif args.action == "judge":
        asyncio.run(score())
    else:
        report(args.labels)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, LimitReached, ValueError) as exc:
        raise SystemExit(str(exc)) from None
