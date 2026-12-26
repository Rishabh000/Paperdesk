"""Local metadata-only trace reports for frozen evaluations."""
import html
import json
from contextlib import contextmanager

from paperdesk.agent import monitor


def failed_step(runs, error):
    last = runs[-1] if runs else {}
    for span in reversed(last.get("steps", [])):
        if span.get("failure") and span["failure"] != "restriction":
            return span["name"], span["failure"]
    detail = str(error)
    if detail.startswith(("missing ", "unsupported ")):
        return "Generate response", "answer_check"
    if "approval" in detail:
        return "Approval interrupt", "approval_mismatch"
    if detail.startswith("expected "):
        return "Invoke LLM", "tool_selection"
    if "restriction" in detail or "session" in detail:
        return "Retrieve memory", "memory_check"
    return "Evaluation check", last.get("failure", monitor.category(error))


@contextmanager
def case_trace(directory, key, transcript):
    runs = []
    case_token = monitor.CASE.set(key)
    token = monitor.CAPTURE.set(runs)
    failure = None
    try:
        yield
    except Exception as exc:
        name, category = failed_step(runs, exc)
        failure = {"turn": len(transcript) + 1, "step": name, "category": category}
        raise
    finally:
        monitor.CAPTURE.reset(token)
        monitor.CASE.reset(case_token)
        folder = directory / "traces"
        folder.mkdir(exist_ok=True, parents=True)
        filename = key.replace("/", "-")
        report = {"case": key, "failure": failure, "runs": runs}
        (folder / (filename + ".json")).write_text(json.dumps(report, indent=2))
        page = ["""<!doctype html><meta charset=utf-8><title>Paperdesk trace</title>
<style>body{max-width:960px;margin:3rem auto;background:#11131d;color:#eef;font:16px/1.5 system-ui}
section{padding:16px;background:#1b1e30;margin:16px 0;border-radius:12px}small{color:#bec0dc}
pre{white-space:pre-wrap}strong{color:#ffa79e}</style>""", "<h1>" + html.escape(key) + "</h1>"]
        if failure:
            page.append(f"<strong>Turn {failure['turn']} · {failure['step']} · {failure['category']}</strong>")
        for run in runs:
            page.append(f"<section><b>{run['action']} · {run['duration_ms']} ms</b> <small>{run['id']}</small>")
            if run.get("langsmith_url", "").startswith("https://"):
                page.append(f'<a style="color:#bdb5ff" href="{html.escape(run["langsmith_url"])}">Open in LangSmith</a>')
            for step in run["steps"]:
                label = step["name"] + " " + step.get("tool", "")
                info = step.get("failure", step.get("status", "OK"))
                page.append(f"<p>{html.escape(label)} · {step['duration_ms']} ms · {info}</p>")
            page.append("<details><summary>Metadata</summary><pre>" +
                        html.escape(json.dumps(run, indent=2)) + "</pre></details></section>")
        (folder / (filename + ".html")).write_text("\n".join(page))


def index(directory, keys):
    links = []
    for key in keys:
        name = key.replace("/", "-")
        report = json.loads((directory / "traces" / (name + ".json")).read_text())
        failure = report["failure"]
        detail = "Passed" if not failure else f"Turn {failure['turn']} · {failure['step']} · {failure['category']}"
        links.append((not failure, f'<li><a href="traces/{name}.html">{html.escape(key)}</a> · {detail}</li>'))
    (directory / "traces.html").write_text(
        '<!doctype html><meta charset=utf-8><title>Paperdesk eval traces</title>'
        '<main style="font:16px/1.9 system-ui;margin:3rem auto;max-width:900px"><h1>Evaluation traces</h1><ul>' +
        "\n".join(line for _, line in sorted(links)) + "</ul></main>")
