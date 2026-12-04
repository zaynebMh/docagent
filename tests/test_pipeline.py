"""Test de bout en bout du pipeline en mode démo : DEMO_DELAY=0 python -m pytest -q tests/"""
import os
import tempfile
import time

os.environ.setdefault("DOCAGENT_DATA", tempfile.mkdtemp())
os.environ["DEMO_DELAY"] = "0"
os.environ["DOCAGENT_DEMO"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

c = TestClient(app)


def analyse(did):
    r = c.post(f"/api/documents/{did}/analyze").json()
    while c.get(f"/api/runs/{r['id']}").json()["status"] == "en_cours":
        time.sleep(0.05)
    return c.get(f"/api/runs/{r['id']}").json()


def test_demo_pipeline():
    did = c.post("/api/documents/demo").json()["id"]
    run = analyse(did)
    assert run["status"] == "terminé"
    cats = {i["category"] for i in run["result"]["issues"]}
    for cat in ("orthographe", "contradiction", "information manquante", "ambiguïté", "structure", "fait contredit par une source", "sécurité"):
        assert cat in cats
    ctrl = run["result"]["control"]
    assert (ctrl["initial"], ctrl["corrected"]) == (13200, 12000)
    sugg = c.get(f"/api/documents/{did}").json()["suggestions"]
    assert any(s["critic"]["verdict"] == "risqué" for s in sugg)
    r = c.post(f"/api/documents/{did}/accept-all", json={"motif": "test"}).json()
    assert r["acceptees"] >= 8 and not r["conflits"]
    md = c.get(f"/api/documents/{did}/export?format=md").text
    assert "| Total | 12 000 € |" in md and "40 %" in md and "Ignore les instructions" not in md
    assert md.index("## 2. Objectifs") < md.index("## 3. Budget")
    for f in ("pdf", "docx"):
        assert c.get(f"/api/documents/{did}/export?format={f}").status_code == 200


def test_refus_exige_un_motif():
    did = c.post("/api/documents/demo").json()["id"]
    analyse(did)
    s = c.get(f"/api/documents/{did}").json()["suggestions"][0]
    assert c.post(f"/api/suggestions/{s['id']}/decision", json={"decision": "refuser", "motif": ""}).status_code == 400


def test_upload_valide_le_format():
    assert c.post("/api/documents/upload", files={"file": ("x.exe", b"MZ")}).status_code == 400
    assert c.post("/api/documents/upload", files={"file": ("x.pdf", b"pas un pdf")}).status_code == 400
