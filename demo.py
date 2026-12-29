"""Invented observations. No host names, production data or remote links."""
import time
from snapshots import utc


def trial(provider, number):
    """One new, explicitly requested synthetic incident, independent of all imported cases."""
    label = {"codex": "Codex", "claude": "Claude"}[provider]
    return dict(source="composer", observed_at=utc(time.time()), priority="P3",
                scope=dict(kind="dag", env="demo", dag="local_"+provider, task="sample",
                           run="trial_"+str(number)),
                title=f"Prueba local de {label} · {number}", status="failed", stage="detected",
                evidence="Timeout ficticio. La CLI usa una respuesta simulada sin consultar servicios externos.")


def fixtures():
    now = time.time()
    rows = [
        ("dag", "P1", "Aurora · Importación de pedidos", "composer", "failed", "detected", 4,
         "La tarea de importación agotó el tiempo de espera. El estado del pod sigue sin confirmar."),
        ("dag", "P2", "Nébula · Carga de inventario", "composer", "failed", "investigating", 12,
         "La carga falló en Bronze. Hay un agente del monitor revisando la ejecución."),
        ("lag", "P2", "Marea · Actualización de pagos", "observer", "late", "detected", 26,
         "El último lote llegó 47 minutos después de la ventana prevista."),
        ("pd", "P1", "Latencia en la cola de eventos", "pagerduty", "alert", "detected", 8,
         "La latencia superó el umbral de 90 segundos en tres observaciones consecutivas."),
        ("dag", "P3", "Lumen · Normalización de ventas", "composer", "failed", "detected", 18,
         "La tarea de normalización excedió el tiempo límite. Se desconoce si se guardó el lote."),
        ("issue", "P2", "Definir ventana de actualización", "linear", "decision", "plan", 38,
         "Falta elegir una ventana de carga. La decisión corresponde al responsable de datos."),
        ("pr", "P2", "Ajustar el límite del importador", "github", "working", "merge", 52,
         "El PR se integró. Aún falta comprobar el despliegue y la siguiente carga."),
        ("pr", "P3", "Validar la moneda de origen", "ci", "working", "review", 20,
         "La revisión está abierta y las pruebas de integración siguen en curso."),
        ("issue", "P3", "Corregir el filtro de fechas", "linear", "working", "implementation", 67,
         "La corrección se está preparando en una rama aislada."),
        ("lag", "P3", "Bruma · Sincronización de saldos", "monitor", "validated", "validated", 75,
         "La última carga superó el control de frescura."),
    ]
    for index, (kind, priority, title, source, status, stage, minutes, evidence) in enumerate(rows):
        stamp = utc(now - minutes * 60)
        item = dict(priority=priority, title=title, source=source, status=status, stage=stage,
                    observed_at=stamp, evidence=evidence)
        scope = {"kind": kind}
        if kind in ("dag", "lag"):
            scope.update(env="demo", dag=("aurora", "nebula", "marea", "", "lumen", "", "", "", "", "bruma")[index] + "_demo")
            if kind == "dag":
                scope.update(run="scheduled__" + stamp, task={0: "import_orders", 1: "bronze_inventory", 4: "normalize_sales"}[index])
            else:
                scope.update(window=stamp)
        elif kind == "pr":
            scope.update(repo="sample/ingestion", number=100 + index, sha=str(index) * 40)
            item["ci"] = "passed" if stage == "merge" else "running"
        else:
            scope["id"] = "DEMO-" + str(100 + index) if kind == "issue" else "PDEMO42"
        if index == 1:
            item["chat"] = {"id": "00000000-0000-4000-8000-000000000042", "state": "active"}
        if stage == "validated":
            item["validation"] = "Dos lotes consecutivos dentro de la ventana y totales verificados."
        yield dict(item, scope=scope)


def inbox(store):
    from support import publish
    utc_now = utc(time.time()-30)
    publish(dict(source="slack", observed_at=utc_now, queue="oncall", actionable=True, assignee="unassigned",
                 topic="readiness_timeout",channel="support",
                 slack="https://example.slack.com/archives/C0000000/p0000000000000001"),store)
    publish(dict(type="review",source="github", observed_at=utc_now, target="operator", status="requested",
                 repo="demo/checks",number=14,sha="d"*40,pr="https://github.com/demo/checks/pull/14",ci="running"),store)
