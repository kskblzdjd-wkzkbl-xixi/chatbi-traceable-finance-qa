# -*- coding: utf-8 -*-
# preflight.py — 上线前自检（依赖/数据/索引/服务健康）：python preflight.py
# 目标：演示/面试/部署前 10 秒内发现"环境没起、模型没拉、索引过期、数据没灌、服务没监听"等问题
import hashlib
import json
import os
import sys
import urllib.request

import pymysql

from settings import DB, OLLAMA_URL, LLM_MODEL, EMBED_MODEL, HOST, PORT
from rag_corpus import CORPUS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS = []


def ok(name, msg):
    RESULTS.append(('PASS', name, msg))
    print(f'[PASS] {name}: {msg}')


def warn(name, msg):
    RESULTS.append(('WARN', name, msg))
    print(f'[WARN] {name}: {msg}')


def fail(name, msg):
    RESULTS.append(('FAIL', name, msg))
    print(f'[FAIL] {name}: {msg}')


def check_mysql():
    required = ['contract_tb', 'payment_tb', 'fin_report_tb', 'contract_main_tb',
                'contract_change_tb', 'contract_party_tb', 'contract_acceptance_tb',
                'contract_pay_stage_tb', 'contract_receive_stage_tb']
    try:
        conn = pymysql.connect(connect_timeout=3, read_timeout=3, **DB)
        with conn.cursor() as cur:
            cur.execute('SHOW TABLES')
            tables = {r[0] for r in cur.fetchall()}
            missing = [t for t in required if t not in tables]
            if missing:
                fail('MySQL 业务表', f'缺少表: {missing}（先 python load_data.py）')
            else:
                cur.execute('SELECT COUNT(*) FROM contract_main_tb')
                n = cur.fetchone()[0]
                ok('MySQL 业务表', f'{len(required)} 张必需表齐全，contract_main_tb={n} 行')
            spark = ['spark_contract_metrics', 'spark_project_summary']
            if all(t in tables for t in spark):
                cur.execute('SELECT COUNT(*) FROM spark_contract_metrics')
                m = cur.fetchone()[0]
                ok('Spark 结果表', f'spark_contract_metrics={m} 行，spark_project_summary 存在')
            else:
                warn('Spark 结果表', '未生成（可选：python spark_analytics.py；Agent 会自动回退明细层）')
        conn.close()
    except Exception as e:
        fail('MySQL 连接', str(e)[:160])


def check_ollama():
    try:
        with urllib.request.urlopen(OLLAMA_URL.rstrip('/') + '/api/tags', timeout=5) as r:
            j = json.loads(r.read().decode('utf-8'))
        names = {m.get('name', '') for m in j.get('models', [])}
        missing = []
        for need in (LLM_MODEL, EMBED_MODEL):
            if not any(n == need or n.startswith(need + ':') for n in names):
                missing.append(need)
        if missing:
            fail('Ollama 模型', f'缺少模型 {missing}（ollama pull {missing[0]}）')
        else:
            ok('Ollama 模型', f'{LLM_MODEL} + {EMBED_MODEL} 就绪（共 {len(names)} 个模型）')
    except Exception as e:
        fail('Ollama 服务', f'{OLLAMA_URL} 不可用: {str(e)[:120]}')


def check_index():
    idx_dir = os.path.join(BASE_DIR, 'rag_index')
    meta_path = os.path.join(idx_dir, 'index_meta.json')
    if not (os.path.exists(os.path.join(idx_dir, 'index.faiss')) and os.path.exists(meta_path)):
        fail('FAISS 索引', 'rag_index 缺失或不完整（先 python build_index.py）')
        return
    with open(meta_path, encoding='utf-8') as f:
        meta = json.load(f)
    cur_hash = hashlib.sha256(''.join(c['text'] for c in CORPUS).encode('utf-8')).hexdigest()[:16]
    if meta.get('corpus_hash') != cur_hash:
        fail('FAISS 索引', f'语料已变化但索引未重建（meta={meta.get("corpus_hash")} vs 当前={cur_hash}）→ python build_index.py')
    else:
        ok('FAISS 索引', f'count={meta.get("count")}，语料指纹一致 {cur_hash}，领域={meta.get("domains")}')
    if meta.get('count') != len(CORPUS):
        warn('FAISS 索引', f'清单 count={meta.get("count")} 与当前 CORPUS={len(CORPUS)} 不一致')


def check_server():
    url = f'http://127.0.0.1:{PORT}/api/health'
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            j = json.loads(r.read().decode('utf-8'))
        if j.get('status') == 'ok':
            ok('CHATBI 服务', f'{url} status=ok checks={j.get("checks")}')
        else:
            warn('CHATBI 服务', f'status={j.get("status")} checks={j.get("checks")}')
    except Exception:
        warn('CHATBI 服务', f'未启动（部署前执行: python server.py；HOST={HOST} PORT={PORT}）')


def main():
    print(f'=== CHATBI 上线前自检（模型 {LLM_MODEL} / 嵌入 {EMBED_MODEL}）===')
    check_mysql()
    check_ollama()
    check_index()
    check_server()
    fails = [r for r in RESULTS if r[0] == 'FAIL']
    warns = [r for r in RESULTS if r[0] == 'WARN']
    print(f'--- 结果: PASS={len([r for r in RESULTS if r[0] == "PASS"])} WARN={len(warns)} FAIL={len(fails)} ---')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
