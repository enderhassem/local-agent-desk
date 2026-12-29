"""Passive DAG observations from Observer. No raw log, arbitrary summary or prompt input."""
from datetime import date, datetime
import json
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

from snapshots import ingest, require, matches

TASK = {"failed": "La tarea falló.", "upstream_failed": "Falló una dependencia.",
        "timed_out": "La tarea excedió el tiempo de espera.", "deferred": "La tarea quedó diferida.",
        "unknown": "No se confirmó el estado de la tarea."}
RESULTS = {"pending": "Falta confirmar la recuperación.",
           "data_recovered": "Se recuperaron los datos publicados. Falta confirmar la tarea.",
           "validated": "La fuente verificó la tarea y la publicación de datos."}


def observation(event):
    required = {"env", "dag", "run", "task", "source", "observed_at", "task_state"}
    optional = {"priority", "chat", "links", "pod", "checkpoint", "failure", "missing_fields",
                "result", "publication", "historical"}
    require(isinstance(event, dict) and required <= event.keys() <= required | optional)
    require(event["source"] in ("observer", "monitor", "composer", "claude", "codex"))
    state, result = event["task_state"], event.get("result", "pending")
    require(state in (*TASK, "success") and result in RESULTS)
    require(result != "validated" or state == "success")
    require(result != "data_recovered" or state != "success")
    historical = event.get("historical", False)
    require(type(historical) is bool)
    scope = dict(kind="dag", **{k: event[k] for k in ("env", "dag", "run", "task")})
    signals = {k: event[k] for k in ("pod", "checkpoint", "failure") if k in event}
    signals["task"] = state
    summary = [TASK.get(state, "La tarea terminó con éxito.")]
    if "missing_fields" in event:
        count = event["missing_fields"]
        require(type(count) is int and 1 <= count <= 1000 and state != "success")
        summary.append(f"Campos ausentes del contrato: {count}.")
    if "publication" in event:
        pub = event["publication"]
        require(result in ("data_recovered", "validated") and isinstance(pub, dict) and set(pub) == {"through", "at"})
        require(matches(r"\d{4}-\d{2}-\d{2}", pub["through"]) and matches(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", pub["at"]))
        stamp = datetime.fromisoformat(pub["at"][:-1] + "+00:00")
        require(date.fromisoformat(pub["through"]) <= stamp.date() and stamp <= datetime.now(stamp.tzinfo))
        summary.append(f"Publicación recuperada hasta {pub['through']} al corte {pub['at']}.")
    summary.append(RESULTS[result])
    item = dict(scope=scope, source=event["source"], observed_at=event["observed_at"],
                title=f'{scope["dag"]} · {scope["task"]}'[:100], evidence=" ".join(summary),
                priority=event.get("priority", "unknown"), stage="detected", historical=historical,
                signals=signals, status="failed" if state in ("failed","timed_out","upstream_failed") else "working")
    if result == "validated":
        item.update(stage="validated", status="validated", validation=RESULTS[result])
    for name in ("chat", "links"):
        if name in event:
            item[name] = event[name]
    if "links" in item:
        require(isinstance(item["links"], dict))
        if "DAG" in item["links"]:
            require(isinstance(item["links"]["DAG"], str))
            url = urlsplit(item["links"]["DAG"])
            parts = unquote(url.path).split("/")
            path_id = parts[2] if len(parts) >= 3 and parts[1] == "dags" else None
            params = parse_qsl(url.query, keep_blank_values=True, max_num_fields=10)
            expected = {"dag_id": scope["dag"], "task_id": scope["task"],
                        "dag_run_id": scope["run"], "run_id": scope["run"]}
            require(path_id is None or path_id == scope["dag"])
            require(path_id or any(k == "dag_id" for k, v in params))
            require(all(k not in expected or v == expected[k] for k, v in params))
    return item


def publish(event):
    return ingest(observation(event))


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(16385)
        require(len(raw) <= 16384)
        print(publish(json.loads(raw)))
    except (ValueError, TypeError, RecursionError, OverflowError):
        sys.exit("Observación rechazada. Verifica el contrato, el corte UTC y el chat asociado.")
