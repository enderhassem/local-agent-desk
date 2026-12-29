"""Optional browser regressions with a disposable personal ledger and offline providers."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from playwright.sync_api import sync_playwright, expect

from ledger import Ledger
import planning
import refresh
from test_center import CHAT, local_server, sample
from test_refresh import issue, pr


@contextmanager
def panel(root):
    with local_server(root, False, interactive=True) as http, sync_playwright() as pw:
        browser = pw.chromium.launch(chromium_sandbox=True)
        try:
            page = browser.new_page(viewport={"width":1440, "height":960})
            origin = f"http://127.0.0.1:{http.server_port}"
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            def local_only(route):
                if route.request.url.startswith(origin + "/"):
                    route.continue_()
                else:
                    errors.append(route.request.url)
                    route.abort()
            page.route("**/*",local_only)
            page.goto(origin)
            expect(page.locator("#board")).to_be_visible()
            yield page
            if errors:
                raise AssertionError(errors)
        finally:
            browser.close()


DIAGNOSIS = """**Hechos** El lote `ventas` llegó incompleto.

- Verificar la entrada.
- Comparar los totales.

```mermaid
flowchart LR
  A[Entrada] --> B{Validación}
  B --> C[Publicación]
```

```sql
SELECT COUNT(*) FROM ventas;
```"""


def investigate(root):
    store = Ledger(root/"personal",allowed={("staging","sample_0")})
    pid = store.observe(sample(title="Facturas · Validación del lote",evidence="Faltan **dos columnas**."))
    job = store.request(pid,1,"investigate",None,workflow=planning.WORKFLOW)
    store.update(job,"running",chat=CHAT,turn="one")
    plan = store.update(job,"completed",verified=True,note=DIAGNOSIS)
    store.update(plan,"running",turn="two")
    proposal = dict(objetivo="Detectar entradas **incompletas**.",pasos=["Verificar la estructura."],
                    validacion="```python\nif missing:\n\treturn False\n```", riesgos="Mantener el lote anterior.")
    store.update(plan,"completed",verified=True,note=json.dumps(proposal))


def populate(root):
    cases = [issue(id=f"DEMO-{i}",url=f"https://linear.app/demo/issue/DEMO-{i}",state=state)
             for i,state in enumerate(["blocked","in_progress","review","stakeholder_review","backlog","ready_to_start"],1)]
    refresh.reconcile(dict(sources={"linear":"ok","github":"ok"},events=cases+[pr()]),root/"personal",apply=True)


class BrowserTest(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_investigation_plan_history_and_safe_markdown_editor(self):
        investigate(self.root)
        with panel(self.root) as page:
            expect(page.locator(".flow .md strong").first).to_have_text("Hechos")
            expect(page.locator(".flow .md ul li")).to_have_count(2)
            expect(page.locator(".flow .md-diagram img")).to_be_visible(timeout=10000)
            self.assertTrue(page.locator(".flow .md-diagram img").evaluate(
                "img=>img.naturalWidth>0 && img.width<=img.parentElement.clientWidth"))
            expect(page.locator(".flow .md-code .hljs-keyword").first).to_have_text("SELECT")
            expect(page.locator(".flow .md-code").last.locator(".hljs-keyword").first).to_have_text("if")
            page.locator("[data-chat]").first.click()
            expect(page.locator("dialog .md-diagram img")).to_be_visible()
            page.keyboard.press("Escape")
            page.set_viewport_size({"width":390,"height":844})
            page.locator("[data-case]").first.click()
            page.locator("[data-edit-summary]").click()
            body = ('**Corte**\n\n|Origen|Total|\n|---|---:|\n|`lote`|3|\n\n'
                    '<button data-action="restart">Texto</button>\n\n[enlace](javascript:alert(1))\n\n'
                    '![imagen](https://invalid.example/pixel)\n\n```mermaid\ninvalid\n```')
            page.locator('[name="problem"]').fill(body)
            page.locator('[name="note"]').fill("[Ticket](https://linear.app/demo/issue/DEMO-1)")
            page.locator(".editor-tabs button").last.click()
            expect(page.locator(".preview .md-diagram[data-rendered=error] pre")).to_have_text("invalid")
            expect(page.locator(".preview table td code")).to_have_text("lote")
            page.locator(".summary-form [type=submit]").click()
            expect(page.locator("dialog")).not_to_be_visible()
            page.reload()
            page.locator("[data-case]").first.click()
            expect(page.locator(".overview strong")).to_have_text("Corte")
            expect(page.locator(".overview [data-action], .overview a, .overview img")).to_have_count(0)
            expect(page.locator(".overview [data-image]")).to_have_count(1)
            expect(page.locator(".event .md a")).to_have_attribute("rel","noopener noreferrer")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_blocked_claude_attempt_keeps_partial_findings_and_resumes_same_chat(self):
        from unittest.mock import patch
        import claude_local
        from test_claude_work import SPEC
        store = Ledger(self.root/"personal")
        store.interactive = True
        store.claude = claude_local.ClaudeCode()
        pid = store.observe(sample())
        job = store.request(pid,1,"investigate",None,True,workflow=planning.WORKFLOW,assignment=SPEC)
        store.update(job,"running",chat=CHAT)
        tool = "mcp__example__read"
        store.update(job,"blocked",verified=True,turn="one",note="Consulta pendiente.",
                     denied_tools=[tool],partial_answer=json.dumps({"diagnosis":"Falta **evidencia**."}))
        store.observe(sample(age=5))  # A newer observation makes the old workflow stale.
        (self.root/"source"/".git").mkdir(parents=True)
        (store.root/"repositories.json").write_text(json.dumps({"default":str(self.root/"source")}))
        with patch.object(claude_local,"BINARY",Path("/usr/bin/false")), patch("server.Center.refresh_codex"), panel(self.root) as page:
            for panel_id in ("#detail","dialog"):
                report = page.locator(panel_id+" .permission-report")
                expect(report.locator("code").first).to_have_text(tool)
                report.locator(".partial-answer > summary").click()
                expect(report.locator(".md strong")).to_have_text("evidencia")
                if panel_id=="#detail":
                    page.locator("[data-chat]").first.click()
            page.keyboard.press("Escape")
            page.route("**/api/action",lambda route: route.fulfill(status=202,json={}))
            for selector, evidence in [('[data-action="resume"]:not([data-evidence-only])',False),("[data-evidence-only]",True)]:
                with page.expect_request("**/api/action") as request:
                    page.locator(selector).click()
                body = request.value.post_data_json
                self.assertEqual((body["action"],body["chat"],body.get("evidence_only",False)),("resume",CHAT,evidence))
                # The mocked action leaves the case in Guardia while the UI navigates to En progreso.
                expect(page.locator('[data-view="2"]')).to_have_attribute("aria-current","page")
                page.locator('[data-view="0"]').click()

    def test_html_script_preview_has_no_panel_access_and_comments_require_exact_review(self):
        from unittest.mock import patch
        sent=[]
        @contextmanager
        def connect(service, url, review=None):
            yield "@test", "1", "42", lambda text: sent.append(text) or url+"#issuecomment-1"
        evidence = """<p id="result">Inicio</p>
<script>
try { parent.document.body.id='wrong'; }
catch { document.getElementById('result').textContent='Aislado'; }
</script>"""
        store=Ledger(self.root/"personal")
        store.observe(sample(evidence=evidence, links={"PR":"https://github.com/demo/repo/pull/3"}))
        with patch("comments.connection",connect), panel(self.root) as page:
            page.locator("#detail button[data-preview]").first.click()
            expect(page.frame_locator(".active-preview").locator("#result")).to_have_text("Aislado")
            self.assertFalse(page.locator("body").get_attribute("id"))
            page.locator('[data-comment="GitHub"]').click()
            editor=page.locator("dialog textarea")
            editor.fill("<b>First</b>")
            page.locator("dialog [type=submit]").click()
            expect(page.locator("dialog [role=status]")).to_contain_text("@test")
            editor.fill("Reviewed")
            page.locator("dialog [type=submit]").click()
            expect(page.locator("dialog [role=status]")).to_contain_text("@test")
            self.assertEqual(sent,[])
            page.locator("dialog [type=submit]").click()
            expect(page.locator("dialog .comment-form a")).to_have_attribute("href","https://github.com/demo/repo/pull/3#issuecomment-1")
            self.assertEqual(sent,["Reviewed"])

    def test_history_opens_the_older_native_chat_when_the_latest_chat_is_isolated(self):
        from unittest.mock import patch
        import claude_local
        from test_claude_work import SPEC
        from providers import DEFAULT
        store = Ledger(self.root/"personal")
        store.interactive = True
        store.repo = self.root/"source"
        (store.repo/".git").mkdir(parents=True)
        (store.root/"repositories.json").write_text(json.dumps({"default":str(store.repo)}))
        store.claude = claude_local.ClaudeCode()
        store.checked.add("codex")
        store.codex_route = "fixture"
        pid = store.observe(sample())
        job = store.request(pid,1,"investigate",None,True,workflow=planning.WORKFLOW,assignment=SPEC)
        Path(job["repo"]).mkdir(parents=True)
        store.update(job,"running",chat=CHAT)
        store.update(job,"blocked",verified=True,turn="one",receipt="cli-local:fixture")
        card, = store.board()["cases"]
        job = store.request(pid,card["revision"],"restart",CHAT,True,workflow=planning.WORKFLOW,assignment=DEFAULT)
        other = CHAT[:-1]+"2"
        store.update(job,"running",chat=other)
        store.update(job,"blocked",verified=True,turn="two",receipt="fixture")
        with patch("server.Center.refresh_codex"), panel(self.root) as page:
            expect(page.locator("#detail [data-desktop]")).to_be_disabled()
            page.locator("#detail button[data-chat]").click()
            expect(page.locator(f'dialog [data-desktop="{other}"]')).to_be_disabled()
            with patch("server.subprocess.run") as launch:
                with page.expect_response("**/api/desktop") as opened:
                    page.locator(f'dialog [data-desktop="{CHAT}"]').click()
                self.assertEqual(opened.value.status,202)
                self.assertEqual(launch.call_args.args[0][-3:],["--desktop","--resume",CHAT])

    def test_external_review_streams_then_offers_new_or_same_chat(self):
        from contextlib import ExitStack
        from time import time
        from unittest.mock import patch
        from test_implementation import profile
        from test_reviews import pr as review_pr
        store = Ledger(self.root/"personal")
        (self.root/".git").mkdir()
        (store.root/"repositories.json").write_text(json.dumps(
            {"default":str(self.root),"github":["example/project"]}))
        store.observe(review_pr(chat=dict(id=CHAT,state="active")))
        state, message = "active", "Comparando las ramas"
        assignment = dict(provider="codex",model="gpt-6.2-astra",effort="medium")
        turn = CHAT[:-1]+"2"
        def read(store,chat,scope):
            now = time()
            return dict(chat=chat,state=state,assignment=assignment,turn=turn,
                        reusable=state=="completed",reason="",updated=now,
                        events=[dict(label="Codex",text=message,at=now)])
        submitted = []
        def intercept(route):
            submitted.append(route.request.post_data_json)
            route.fulfill(status=202,json={})
        with ExitStack() as stack:
            stack.enter_context(patch("server.Center.refresh_codex",profile))
            stack.enter_context(patch("external_reviews.read",read))
            stack.enter_context(patch("claude_local.BINARY",Path("/usr/bin/false")))
            page = stack.enter_context(panel(self.root))
            page.route("**/api/review",intercept)
            page.get_by_role("button",name="Reviews · 1").click()
            expect(page.locator("[data-case]")).to_contain_text("Review externo en curso",timeout=10000)
            detail = page.locator(".pr-review")
            expect(detail).to_contain_text("Review externo en curso")
            expect(detail.locator("[data-review]:enabled,[data-reuse-review]:enabled,[data-cancel-review]")).to_have_count(0)
            page.set_viewport_size({"width":390,"height":844})
            page.locator("[data-case]").click()
            detail.locator("[data-watch-external]").click()
            feed = page.locator("dialog .watch-events")
            expect(feed).to_contain_text(message,timeout=10000)
            message = "Verificando los cambios"
            expect(feed).to_contain_text(message,timeout=10000)
            self.assertTrue(page.locator("dialog").evaluate("el => el.scrollWidth <= el.clientWidth"))
            page.keyboard.press("Escape")
            state = "completed"
            expect(detail.locator("[data-review]")).to_be_enabled(timeout=15000)
            detail.locator("[data-review]").click()
            page.locator("dialog [data-pick=provider]").select_option("claude")
            page.locator("dialog [data-pick=model]").select_option("claude-sonnet-5-6")
            expect(page.locator("#confirm")).to_be_enabled()
            page.keyboard.press("Escape")
            detail.locator("[data-reuse-review]").click()
            expect(page.locator("dialog")).to_contain_text(CHAT)
            expect(page.locator("dialog")).to_contain_text(assignment["model"])
            self.assertEqual(submitted,[])
            with page.expect_response("**/api/review"):
                page.locator("#confirm").click()
            request, = submitted
            self.assertEqual(request["reuse"],dict(chat=CHAT,turn=turn))
            self.assertEqual(request["assignment"],assignment)

    def test_review_of_monitored_pr_keeps_draft_private_until_confirmation(self):
        from contextlib import ExitStack
        from threading import Event
        from unittest.mock import patch
        import reviews
        store=Ledger(self.root/"personal")
        (self.root/"source"/".git").mkdir(parents=True)
        (store.root/"repositories.json").write_text(json.dumps(
            {"default":str(self.root/"source"),"github":["demo/repo"]}))
        store.observe(sample())
        pid=store.observe(sample(title="Actualizar validación",source="github",status="decision",stage="review",
                                 scope=dict(kind="pr",repo="demo/repo",number=7,sha="a"*40),
                                 chat=dict(id=CHAT,state="completed")))
        store.propose(pid,1,"review")
        target=dict(head="b"*40,base="c"*40)
        sent,lookups,assignments=[],[],[]
        proceed = Event()
        def run(store,job,stop):
            assignments.append(job["assignment"])
            number=job["id"]
            store.update(job,"running",chat=CHAT[:-1]+str(number+1))
            job["activity"].add("Claude","Review in progress")
            proceed.wait(20)
            report=dict(**target,skill=str(reviews.SKILL),verdict="Un hallazgo",summary="Cambia la validación",
                        findings=[dict(title="Sin entrada",body="Falla con **cero** filas.",draft="Check empty inputs.")],
                        limitations="Sin validación externa")
            store.update(job,"completed",turn="turn",verified=True,receipt="fixture",note=json.dumps(report))
        @contextmanager
        def connect(service,url,review=None):
            lookups.append(review)
            yield "@test","1","7",lambda text: sent.append(text) or url+"#issuecomment-1"
        with ExitStack() as stack:
            for name,value in [("server.Center.refresh_codex",lambda center:None),("claude_local.BINARY",Path("/usr/bin/false")),
                               ("claude_local.run",run),("reviews.instructions",lambda job:"Review"),
                               ("review_source.prepare",lambda store,job:target),("comments.connection",connect)]:
                stack.enter_context(patch(name,value))
            stack.enter_context(patch("external_reviews.read",return_value=None))
            recheck=stack.enter_context(patch("review_source.target",return_value=target))
            page=stack.enter_context(panel(self.root))
            page.get_by_role("button",name="Reviews · 1").click()
            expect(page.locator("[data-case]")).to_have_count(1)
            page.locator("[data-review]").click()
            page.locator("dialog [data-pick=provider]").select_option("claude")
            page.locator("dialog [data-pick=model]").select_option("claude-sonnet-5-6")
            page.locator("dialog [data-pick=effort]").select_option("high")
            page.locator("#confirm").click()
            result=page.locator(".pr-review > .review-result")
            try:
                result.locator("[data-watch]").click(timeout=10000)
                expect(page.locator(".watch-events")).to_contain_text("Review in progress")
                expect(page.locator(".watch .history-id")).not_to_have_text(CHAT)
                expect(page.locator(".watch [data-desktop]")).to_have_count(0)
                page.keyboard.press("Escape")
            finally:
                proceed.set()
            expect(result.locator("article strong")).to_have_text("cero",timeout=10000)
            self.assertEqual(assignments,[dict(provider="claude",model="claude-sonnet-5-6",effort="high")])
            expect(result).to_contain_text("bbbbbbbb")
            expect(page.locator(".thread-id")).to_have_text(CHAT)
            page.set_viewport_size({"width":390,"height":844})
            page.locator("[data-case]").click()
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
            page.locator("[data-finding]").click()
            expect(page.locator("dialog textarea")).to_have_value("Check empty inputs.")
            self.assertEqual(lookups,[])
            page.locator("dialog [type=submit]").click()
            expect(page.locator("dialog [role=status]")).to_contain_text("@test")
            self.assertEqual(sent,[])
            page.locator("dialog [type=submit]").click()
            expect(page.locator("dialog .comment-form a")).to_be_visible()
            self.assertEqual(lookups,[target,target])
            self.assertEqual(sent,["Check empty inputs."])
            page.keyboard.press("Escape")
            recheck.return_value=dict(target,head="d"*40)
            page.locator("[data-review]").click()
            page.locator("#confirm").click()
            expect(page.locator(".pr-review > details")).to_have_count(1,timeout=10000)
            expect(result.locator("article")).to_have_count(1,timeout=10000)
            expect(page.locator("[data-finding]")).to_have_count(0)
            expect(page.locator("[data-review]")).to_be_enabled()

    @contextmanager
    def permission_panel(self):
        from unittest.mock import patch
        import codex_local
        from test_implementation import setup
        from test_permissions import AskingProvider
        setup(self.root)
        rpc = AskingProvider()
        rpc.diagnosis = json.dumps(dict(diagnosis="Partial **evidence**",summary=dict(status="Unconfirmed")))
        def profile(center):
            center.store.checked.add("codex")
            center.store.codex_route = codex_local.route_identity(rpc.call("account/read"))
        with patch("server.Center.refresh_codex",profile), patch("codex_local.connect",rpc.client), panel(self.root) as page:
            yield page, rpc

    def test_decisions_pin_live_permissions_above_filtered_source_groups(self):
        from support import publish
        from test_support import event
        store = Ledger(self.root/"personal")
        for ticket, state, status in (("DEMO-1","Blocked","decision"), ("DEMO-2","Backlog","decision"),
                                      ("DEMO-3","Backlog","working")):
            store.observe(sample(title=ticket, scope=dict(kind="issue",id=ticket), source="linear",
                                 linear_status=state, status=status))
        store.observe(sample(title="Demo PR", source="github", status="decision", stage="review",
                             scope=dict(kind="pr",repo="demo/repo",number=7,sha="a"*40)))
        thread = publish(event(assignee="operator"), store)
        store.propose(thread, 1, "implementation")
        with self.permission_panel() as (page, _):
            def show_all():
                page.locator("#linearFilter").click()
                page.locator("[data-preset=all]").click()
                page.locator("[data-apply-linear]").click()

            page.locator('[data-view="2"]').click()
            show_all()
            ticket = page.locator("[data-case]").filter(has_text="DEMO-3")
            ticket.click()
            page.locator('[data-action="investigate"]').click()
            expect(page.locator("#detail [data-permission]")).to_be_visible(timeout=10000)
            page.reload()  # Restore the default Linear filter while the agent waits.
            page.locator('[data-view="1"]').click()
            groups = page.locator("[data-decision-group]")
            expect(groups.first).to_have_attribute("data-decision-group","permissions")
            expect(page.locator("[data-case]")).to_have_count(4)
            for group, title in (("linear","DEMO-1"), ("github","Demo PR"), ("slack","#support")):
                expect(page.locator(f"[data-decision-group={group}] [data-case]")).to_contain_text(title)
            permissions = page.locator("[data-decision-group=permissions]")
            expect(permissions.locator("[data-case]")).to_contain_text("DEMO-3")
            show_all()
            linear = page.locator("[data-decision-group=linear]")
            expect(linear).to_contain_text("DEMO-2")
            expect(ticket).to_have_count(1)
            linear.locator("[data-case]").first.click()
            ticket.click()
            expect(page.locator("#detail [data-permission]")).to_be_visible()
            permissions.locator("[data-permission]").click()
            page.locator("dialog [data-deny]").click()
            expect(permissions).to_have_count(0)
            expect(linear).to_contain_text("DEMO-3")
            expect(ticket).to_have_count(1)

    def test_permission_review_partial_history_and_open_on_mobile(self):
        from unittest.mock import patch
        with self.permission_panel() as (page, rpc):
            page.set_viewport_size({"width":390,"height":844})
            page.locator("[data-case]").first.click()
            page.locator('[data-action="investigate"]').click()
            page.locator("#detail [data-watch]").click(timeout=10000)
            expect(page.locator("#detail [data-desktop]")).to_have_count(0)
            feed = page.locator(".watch-events")
            expect(feed).to_contain_text("Checking input")
            expect(feed).to_contain_text("Validating <input>")
            expect(feed.locator("input")).to_have_count(0)
            expect(page.locator('#detail a[href^="codex:"]')).to_have_attribute("href","codex://threads/"+CHAT)
            rpc.activity.add("Codex","New update")
            expect(feed).to_contain_text("New update")
            page.locator(".watch [data-record]").click()
            page.locator("dialog [data-watch]").click()
            expect(feed).to_contain_text("New update")
            self.assertEqual(len(rpc.inputs),1)
            page.locator(".watch [data-permission]").click()
            expect(page.locator(".permission-review")).to_contain_text("printf example")
            self.assertTrue(page.locator("dialog").evaluate("d=>d.scrollWidth<=d.clientWidth"))
            page.locator("dialog [data-deny]").click()
            page.locator("#detail .partial-answer > summary").click(timeout=10000)
            expect(page.locator("[data-evidence-only]")).to_have_count(0)
            expect(page.locator("#detail .partial-answer strong")).to_have_text("evidence",timeout=10000)
            expect(page.locator("[data-authorize]")).to_have_count(0)
            page.locator(".thread-id").click()
            expect(page.locator("dialog .partial-answer")).to_contain_text("Unconfirmed")
            with patch("server.subprocess.run") as launch:
                with page.expect_response("**/api/desktop") as opened:
                    page.locator("dialog [data-desktop]").click()
                self.assertEqual(opened.value.status,202)
                self.assertEqual(launch.call_args.args[0][-1],"codex://threads/"+CHAT)

    def test_personal_skill_preview_and_stage_check_on_mobile(self):
        from unittest.mock import patch
        from test_implementation import setup, profile, respond
        setup(self.root)
        with patch("server.Center.refresh_codex",profile), patch("codex_local.run",side_effect=respond), panel(self.root) as page:
            page.set_viewport_size({"width":390,"height":844})
            page.locator("[data-skills]").click()
            page.locator("#skill-stage").select_option("detected")
            page.locator(".skill-editor textarea").fill("Verify **the source**")
            page.get_by_role("button",name="Vista previa").click()
            expect(page.locator("dialog .preview strong")).to_have_text("the source")
            page.locator("[data-save-skill]").click()
            expect(page.locator("#skill-version")).to_contain_text("Personalizada")
            self.assertTrue(page.locator("dialog").evaluate("d=>d.scrollWidth<=d.clientWidth"))
            page.locator("dialog [data-dismiss]").click()
            page.locator("[data-case]").first.click()
            page.locator("[data-check]").click()
            expect(page.locator("#skill-preview strong")).to_have_text("the source")
            page.locator("#confirm").click()
            expect(page.locator(".stage-report .result")).to_have_text("Local",timeout=10000)
            expect(page.locator(".flow")).to_have_count(0)

    def test_reviewed_local_plan_executes_on_mobile_and_shows_the_result(self):
        from unittest.mock import patch
        from test_implementation import setup, profile, respond
        setup(self.root)
        with patch("server.Center.refresh_codex",profile), patch("codex_local.run",side_effect=respond), panel(self.root) as page:
            page.set_viewport_size({"width":390,"height":844})
            page.locator("[data-case]").first.click()
            page.locator('[data-action="investigate"]').click()
            page.locator("[data-authorize]").click(timeout=12000)
            expect(page.locator("dialog")).to_contain_text(CHAT)
            page.locator("#confirm").click()
            expect(page.locator(".flow .result")).to_have_text("Local", timeout=10000)
            expect(page.locator(".row-stage").first).to_contain_text("Review")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_follow_from_list_and_remove_from_mobile_detail_across_linear_filters(self):
        populate(self.root)
        with panel(self.root) as page:
            page.locator('[data-view="2"]').click()
            page.locator("#linearFilter").click()
            page.locator("[data-preset=all]").click()
            page.locator("[data-apply-linear]").click()
            page.locator("[data-case]").filter(has_text="DEMO-1").click()
            page.locator("#list").get_by_role("button", name="Añadir a Seguimiento · DEMO-5").click()
            following = page.get_by_role("button", name="Seguimiento · 1")
            expect(following).to_be_visible()
            expect(page.locator("#detail h2")).to_contain_text("DEMO-1")
            page.reload()
            page.locator('[data-view="2"]').click()
            expect(page.locator("[data-case]").filter(has_text="DEMO-5")).to_have_count(0)
            page.set_viewport_size({"width":375, "height":810})
            following.click()
            expect(page.locator("#linearFilter")).to_be_hidden()
            expect(page.locator("[data-case]")).to_have_count(1)
            expect(page.locator("[data-case]")).to_contain_text("DEMO-5")
            page.locator("[data-case]").click()
            remove = page.locator("#detail [data-follow]")
            expect(remove).to_have_attribute("aria-pressed", "true")
            remove.click()
            expect(page.locator("#list .empty")).to_be_visible()
            expect(page.get_by_role("button", name="Seguimiento · 0")).to_be_visible()

    def test_linear_selection_leaves_pull_requests_visible(self):
        populate(self.root)
        with panel(self.root) as page:
            page.locator('[data-view="2"]').click()
            rows = page.locator("[data-case]")
            expect(rows).to_have_count(5)
            for number in (1,2,3,4):
                expect(rows.filter(has_text=f"DEMO-{number}")).to_have_count(1)
            page.locator("#linearFilter").click()
            page.locator("[data-preset=none]").click()
            page.get_by_role("checkbox",name="Backlog").check()
            page.locator("[data-apply-linear]").click()
            expect(rows).to_have_count(2)
            expect(rows.filter(has_text="DEMO-5")).to_have_count(1)
            expect(rows.filter(has_text="demo/repo")).to_have_count(1)
            page.locator("#linearFilter").click()
            page.locator("[data-preset=all]").click()
            page.locator("[data-apply-linear]").click()
            expect(rows).to_have_count(7)


if __name__=="__main__":
    main()
