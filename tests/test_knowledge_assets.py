# -*- coding: utf-8 -*-
"""知识资产指纹/版本同步校验：清单与实测一致、篡改可检出、--update 可修复。"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_knowledge_assets.py"
MANIFEST = ROOT / "knowledge_assets" / "asset_manifest.json"


def _load():
    spec = importlib.util.spec_from_file_location("check_knowledge_assets", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CKA = _load()


def test_manifest_matches_current_assets():
    assert MANIFEST.exists(), "knowledge_assets/asset_manifest.json 缺失（先 --update 生成）"
    stored = json.loads(MANIFEST.read_text(encoding="utf-8"))
    actual = CKA.compute_manifest()
    assert CKA.diff_manifest(stored, actual) == []
    assert stored["schema_version"] == CKA.SCHEMA_VERSION


def test_manifest_content_semantics():
    stored = json.loads(MANIFEST.read_text(encoding="utf-8"))["assets"]
    alias = stored["metric_alias"]
    assert alias["stats"]["total_candidates"] == 100
    assert alias["stats"]["mapped_seed"] == 41
    assert alias["stats"]["candidate_manual_review"] == 59
    ev = stored["public_eval_v1"]
    assert ev["lines"] == 51
    assert ev["dataset_version"] == "public_finance_eval_v1"
    assert ev["sha256"].startswith("4d05538e")
    rag = stored["rag_corpus"]
    assert rag["count"] == 118 and rag["policy_ok"] is True
    sl = stored["sql_slice_demo_v1"]
    assert sl["batch_id"].startswith("sqlslice-")
    assert sl["eval_ref_version"] == ev["dataset_version"]
    assert sl["reconciliation_ok"] is True


def test_cli_detects_tamper_and_update_repairs(tmp_path):
    tampered = tmp_path / "asset_manifest.json"
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    data["assets"]["metric_alias"]["sha256"] = "0" * 64
    tampered.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    r = subprocess.run([sys.executable, str(SCRIPT), "--manifest", str(tampered), "--json"],
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1
    out = json.loads(r.stdout)
    assert out["ok"] is False
    assert any(d["asset"] == "metric_alias" and d["field"] == "sha256" for d in out["diffs"])

    r2 = subprocess.run([sys.executable, str(SCRIPT), "--manifest", str(tampered), "--update"],
                        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r2.returncode == 0, r2.stdout + r2.stderr
    r3 = subprocess.run([sys.executable, str(SCRIPT), "--manifest", str(tampered), "--json"],
                        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert r3.returncode == 0
    assert json.loads(r3.stdout)["ok"] is True


def test_cli_default_passes():
    r = subprocess.run([sys.executable, str(SCRIPT)], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS" in r.stdout
