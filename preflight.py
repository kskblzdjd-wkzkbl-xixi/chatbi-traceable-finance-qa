# -*- coding: utf-8 -*-
# preflight.py — 上线前自检（依赖/数据/索引/服务健康）：python preflight.py
# 目标：演示/面试/部署前 10 秒内发现"环境没起、模型没拉、索引过期、数据没灌、服务没监听"等问题
import hashlib
import json
import os
import sys
import urllib.request

import pymysql

from settings import (DB, OLLAMA_URL, LLM_MODEL, EMBED_MODEL, HOST, PORT,
                      LLM_PROVIDER, OPENAI_BASE_URL, OPENAI_API_KEY, OPENAI_MODEL,
                      VLLM_BASE_URL, VLLM_API_KEY,
                      EMBED_PROVIDER, EMBED_BASE_URL, EMBED_API_KEY)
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


_OLLAMA_NAMES = None


def _ollama_names():
    global _OLLAMA_NAMES
    if _OLLAMA_NAMES is None:
        with urllib.request.urlopen(OLLAMA_URL.rstrip('/') + '/api/tags', timeout=5) as r:
            j = json.loads(r.read().decode('utf-8'))
        _OLLAMA_NAMES = {m.get('name', '') for m in j.get('models', [])}
    return _OLLAMA_NAMES


def _openai_models(base_url, api_key=''):
    base = (base_url or '').rstrip('/')
    if not base:
        raise ValueError('base_url 为空')
    headers = {'Authorization': f'Bearer {api_key}'} if api_key else {}
    urls = [base + '/models']
    if not base.endswith('/v1'):
        urls.append(base + '/v1/models')
    last = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception as e:
            last = e
    raise last


def _has_ollama_model(names, need):
    return any(n == need or n.startswith(need + ':') for n in names)


def check_llm():
    if LLM_PROVIDER == 'openai':
        missing = [k for k, v in (('OPENAI_BASE_URL', OPENAI_BASE_URL),
                                  ('OPENAI_API_KEY', OPENAI_API_KEY),
                                  ('OPENAI_MODEL', OPENAI_MODEL)) if not v]
        if missing:
            fail('LLM 配置', f'缺少 {missing}（DeepSeek / vLLM 等 OpenAI 兼容接口需要）')
        else:
            ok('LLM 配置', f'OpenAI 兼容 {OPENAI_BASE_URL} model={OPENAI_MODEL}')
        return
    if LLM_PROVIDER == 'vllm':
        missing = [k for k, v in (('VLLM_BASE_URL', VLLM_BASE_URL),
                                  ('VLLM_API_KEY', VLLM_API_KEY),
                                  ('LLM_MODEL', LLM_MODEL)) if not v]
        if missing:
            fail('LLM 配置', f'缺少 {missing}（vLLM OpenAI 兼容接口需要）')
            return
        try:
            _openai_models(VLLM_BASE_URL, VLLM_API_KEY)
            ok('vLLM LLM', f'{VLLM_BASE_URL} model={LLM_MODEL}')
        except Exception as e:
            fail('vLLM 服务', f'{VLLM_BASE_URL} 不可用: {str(e)[:120]}')
        return
    try:
        names = _ollama_names()
        if not _has_ollama_model(names, LLM_MODEL):
            fail('Ollama LLM', f'缺少模型 {LLM_MODEL}（ollama pull {LLM_MODEL}）')
        else:
            ok('Ollama LLM', f'{LLM_MODEL} 就绪（共 {len(names)} 个模型）')
    except Exception as e:
        fail('Ollama 服务', f'{OLLAMA_URL} 不可用: {str(e)[:120]}')


def check_multi_agent_egress():
    """P0-2：多 Agent 开启时，外部模型端点必须为本机或内网地址。"""
    import settings
    if not settings.MULTI_AGENT_ENABLED:
        ok('多 Agent 出网', '默认关闭（CHATBI_MULTI_AGENT=0）')
        return
    try:
        import multi_agent
        specs = ([multi_agent.planner_spec()] if settings.MULTI_AGENT_PLANNER_LLM else [])
        specs += list(multi_agent.executor_specs()) + [multi_agent.supervisor_spec()]
    except Exception as e:
        fail('多 Agent 出网', f'模型配置解析失败: {str(e)[:120]}')
        return
    blocked = [(p, m) for p, m in specs if not settings.multi_agent_egress_allowed(p, m)]
    if blocked:
        fail('多 Agent 出网', f'外部端点非本机/内网: {blocked}（请改用本地 Ollama / 内网 vLLM）')
    else:
        ok('多 Agent 出网', f'端点均为本机/内网: {[f"{p}/{m}" for p, m in specs]}')


def check_embedding():
    if EMBED_PROVIDER == 'ollama':
        try:
            names = _ollama_names()
            if not _has_ollama_model(names, EMBED_MODEL):
                fail('Ollama Embedding', f'缺少模型 {EMBED_MODEL}（ollama pull {EMBED_MODEL}）')
            else:
                ok('Ollama Embedding', f'{EMBED_MODEL} 就绪')
        except Exception as e:
            fail('Ollama 服务', f'{OLLAMA_URL} 不可用: {str(e)[:120]}')
        return
    if EMBED_PROVIDER in ('xinference', 'openai'):
        base = EMBED_BASE_URL or ('http://127.0.0.1:9997/v1' if EMBED_PROVIDER == 'xinference' else '')
        if not base:
            fail('Embedding 配置', 'EMBED_PROVIDER=openai 需要配置 EMBED_BASE_URL')
            return
        try:
            key = EMBED_API_KEY or (OPENAI_API_KEY if EMBED_PROVIDER == 'openai' else 'local')
            _openai_models(base, key)
            ok('Embedding 服务', f'{EMBED_PROVIDER} 可达 {base} model={EMBED_MODEL}')
        except Exception as e:
            fail('Embedding 服务', f'{base} 不可用: {str(e)[:120]}')
        return
    fail('Embedding 配置', f'未知 EMBED_PROVIDER: {EMBED_PROVIDER}')


def check_rag_policy():
    """RAG 内容边界门禁：语料来源白名单/长度/原始明细特征 + 检索上下文预算。"""
    try:
        import rag_policy
        report = rag_policy.validate_corpus(CORPUS)
        if not report['ok']:
            fail('RAG 语料策略', f"rag_policy 校验未通过: {len(report['violations'])} 处违规，"
                                f"首条={report['violations'][0]}")
            return
        top_k = int(getattr(__import__('settings'), 'RAG_TOP_K', 4) or 4)
        budget = rag_policy.context_budget(top_k)
        ok('RAG 语料策略', f"语料 {report['count']} 段全部合规；上下文预算 top_k={budget['top_k']} "
                         f"max_chars={budget['max_chars']}")
    except Exception as e:
        fail('RAG 语料策略', f'校验异常: {str(e)[:120]}')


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
    if LLM_PROVIDER == 'openai':
        llm_desc = f'{OPENAI_MODEL}（openai）'
    elif LLM_PROVIDER == 'vllm':
        llm_desc = f'{LLM_MODEL}（vllm）'
    else:
        llm_desc = f'{LLM_MODEL}（ollama）'
    print(f'=== CHATBI 上线前自检（LLM {llm_desc} / Embedding {EMBED_MODEL}（{EMBED_PROVIDER}））===')
    check_mysql()
    check_llm()
    check_multi_agent_egress()
    check_embedding()
    check_rag_policy()
    check_index()
    check_server()
    fails = [r for r in RESULTS if r[0] == 'FAIL']
    warns = [r for r in RESULTS if r[0] == 'WARN']
    print(f'--- 结果: PASS={len([r for r in RESULTS if r[0] == "PASS"])} WARN={len(warns)} FAIL={len(fails)} ---')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
