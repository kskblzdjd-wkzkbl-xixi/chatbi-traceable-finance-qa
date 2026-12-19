import sys
sys.stdout.reconfigure(encoding='utf-8')

import math
import re
import time
import pymysql
from typing import TypedDict, Annotated, Literal
from operator import add

from langchain_ollama import ChatOllama
from langchain_core.prompts import ChatPromptTemplate, FewShotChatMessagePromptTemplate
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

from langchain_ollama import OllamaEmbeddings

from langchain_community.vectorstores import FAISS
from settings import DB, OLLAMA_URL as OLLAMA, LLM_MODEL as MODEL, EMBED_MODEL, STATE_DB, RAG_TOP_K  # ← 配置统一从 settings 读取（.env 可覆盖）
SQL_BLOCK_KEYWORDS = ('insert','update','delete','drop','alter','truncate',
                      'create','grant','revoke','set','call')
SAFE_TABLES = {'contract_tb','payment_tb','fin_report_tb',
               'contract_main_tb','contract_change_tb','contract_party_tb',
               'contract_acceptance_tb','contract_pay_stage_tb','contract_receive_stage_tb'}
SAFE_COLUMNS = {
    'contract_no','contract_name','contract_amount','net_amount',
    'contract_type', 'tax_rate', 'tax_amount', 'remark', 'source_month',
    # payment_tb（物业付款台账，18 列）
    'company', 'project_code', 'project_name', 'contract_no', 'contract_name',
    'party_a', 'party_b', 'cat1', 'cat2', 'sign_date', 'dept', 'handler',
    'start_date', 'contract_amount', 'net_amount', 'tax_amount',
    'paid_amount', 'unpaid_amount',
    # fin_report_tb（财务月报指标，7 列）
    'report_type', 'item', 'row_no', 'month_amount', 'ytd_amount',
    'prev_ytd_amount', 'report_month',
    # contract_main_tb（合同台账主表）
    'settlement_amount', 'payable_unpaid', 'received_amount', 'receivable_unpaid', 'change_count',
    # contract_change_tb（变更阶段子表）
    'change_no', 'change_date', 'changed', 'reason', 'change_amount', 'new_amount',
    # contract_party_tb（相对方子表）
    'party_name', 'party_role',
    # contract_acceptance_tb（验收阶段子表）
    'acceptance_unit', 'acceptor', 'acceptance_date',
    # contract_pay_stage_tb（付款阶段子表）
    'pay_date', 'pay_amount', 'pay_doc_no',
    # contract_receive_stage_tb（收款阶段子表）
    'receive_date', 'receive_amount', 'receive_doc_no',
}
SQL_KEYWORDS = {
    'select','from','where','group','by','order','limit','having','as', 'and', 'or', 'not', 'in', 'between', 'like', 'is', 'null',
    'distinct', 'on', 'join', 'left', 'right', 'inner', 'full', 'outer',
    'asc', 'desc',
    'sum', 'count', 'avg', 'min', 'max', 'if', 'nullif', 'coalesce', 'round',
    'existing', 'matches',
}
def check_sql_whitelist(sql: str) -> str:
    if not sql:
        return '空 SQL'
    stripped = re.sub(r"'(?:[^'\\]|\\.)*'", "''", sql)
    stripped = re.sub(r'`([a-zA-Z_][a-zA-Z0-9_]*)`', r'\1', stripped)
    ident_toks = re.findall(r'(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?([a-zA-Z_][a-zA-Z0-9_]*)',
                            stripped.lower())
    allowed = SQL_KEYWORDS | SAFE_COLUMNS | SAFE_TABLES
    unknown = {t for t in ident_toks if t not in allowed}
    if unknown:
        return '列名/标识符未在白名单内: ' + ', '.join(sorted(unknown))[:150]
    return 'ok'
class FinanceState(TypedDict):
    question: str
    intent: str
    answer: str
    sql: str
    validation: str
    retry_count: int
    source: str
    slots: dict
    history: Annotated[list,add]
llm = ChatOllama(model=MODEL,base_url=OLLAMA,temperature=0.1,client_kwargs={'timeout': 180.0})
class Intent(TypedDict):
    intent: Literal['sql','rag','chat']
intent_llm =llm.with_structured_output(Intent)
sql_examples = [
    {"q":"二季度服务类收款合同有多少个？",
     "a":"SELECT COUNT(*) FROM contract_tb WHERE source_month='2026Q2' AND contract_type='服务' "},
     {"q":"二季度服务类收款合同税额合计",
      "a":"SELECT SUM(tax_amount) FROM contract_tb WHERE source_month='2026Q2' AND contract_type='服务'"
      },
      {"q": "滨海应急指挥平台项目累计付了多少款？",
     "a": "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='滨海应急指挥平台'"},
    {"q": "8月营业总收入本年累计是多少？",
     "a": "SELECT ytd_amount FROM fin_report_tb WHERE item LIKE '%营业总收入%' AND report_month='202608'"},
    {"q": "上月资产负债表现金及现金等价物是多少？",
     "a": "SELECT month_amount FROM fin_report_tb WHERE item LIKE '%现金%' AND report_month='202608'"},
    {"q": "2026年8月资产总额是多少？",
     "a": "SELECT ytd_amount FROM fin_report_tb WHERE item LIKE '%资产总额%' AND report_month='202608'"},
    {"q": "2026年8月应交所得税是多少？",
     "a": "SELECT ytd_amount FROM fin_report_tb WHERE item LIKE '%应交所得税%' AND report_month='202608'"},
    {"q": "二季度一共签了多少份收款合同？",
     "a": "SELECT COUNT(*) FROM contract_tb WHERE source_month='2026Q2'"},
    {"q": "付款合同里合同金额最高的前三名是什么？",
     "a": "SELECT contract_name, contract_amount FROM payment_tb ORDER BY contract_amount DESC LIMIT 3"},
    {"q": "印花税率0.1%的收款合同有哪些？",
     "a": "SELECT contract_name, tax_rate FROM contract_tb WHERE tax_rate=0.0010"},
    # ---- 合同台账主子表（多表 JOIN）示例 ----
    {"q": "滨海应急指挥平台项目的合同一共变更了几次？",
     "a": "SELECT SUM(contract_main_tb.change_count) FROM contract_main_tb WHERE contract_main_tb.project_name='滨海应急指挥平台'"},
    {"q": "HT-2026-001 合同在付款阶段一共付了多少钱？",
     "a": "SELECT SUM(contract_pay_stage_tb.pay_amount) FROM contract_pay_stage_tb WHERE contract_pay_stage_tb.contract_no='HT-2026-001'"},
    {"q": "滨海应急指挥平台项目已验收的合同有几份？",
     "a": "SELECT COUNT(DISTINCT contract_acceptance_tb.contract_no) FROM contract_acceptance_tb JOIN contract_main_tb ON contract_acceptance_tb.contract_no = contract_main_tb.contract_no WHERE contract_main_tb.project_name='滨海应急指挥平台'"},
    {"q": "临港智慧停车项目变更后合同金额最高是多少？",
     "a": "SELECT MAX(contract_change_tb.new_amount) FROM contract_change_tb JOIN contract_main_tb ON contract_change_tb.contract_no = contract_main_tb.contract_no WHERE contract_main_tb.project_name='临港智慧停车项目'"},
    {"q": "临港智慧停车项目目前付了多少钱？",
     "a": "SELECT SUM(paid_amount) FROM payment_tb WHERE project_name='临港智慧停车项目'"},
    # ---- 合同变更场景补充示例（只追加，不改已有示例）----
    {"q": "HT-2026-001 合同变更后金额是多少？",
     "a": "SELECT MAX(contract_change_tb.new_amount) FROM contract_change_tb WHERE contract_change_tb.contract_no='HT-2026-001'"},
    {"q": "滨海应急指挥平台项目合同变更金额合计多少？",
     "a": "SELECT SUM(contract_change_tb.change_amount) FROM contract_change_tb JOIN contract_main_tb ON contract_change_tb.contract_no = contract_main_tb.contract_no WHERE contract_main_tb.project_name='滨海应急指挥平台'"},
]
example_prompt = ChatPromptTemplate.from_messages([
    ('human', '问：{q}'),
    ('ai',   '答：{a}'),
])
few_shot = FewShotChatMessagePromptTemplate(
    examples=sql_examples,          # 示例是数据：加示例不改模板
    example_prompt=example_prompt,
)
NL2SQL_SYS = """你只输出一条可直接执行的 MySQL SELECT 语句,禁止输出任何解释、注释、markdown 代码块或额外文字。
表名必须一字不差使用：
contract_tb(收款合同台账): 列[contract_no, contract_name, contract_amount, net_amount, contract_type, tax_rate, tax_amount, remark, source_month]
  - 该表所有记录同属一家公司(天晟)，问题里出现"天晟/天晟有线/有线"时【不要】做任何公司过滤
  - contract_type 取值: 服务/施工/租赁/购销/承揽/融资/借款
  - 季度过滤: source_month='2026Q2'
  - tax_rate 为印花税率小数(如0.1%=0.0010, 0.03%=0.0003)：问税率就用 tax_rate=0.0010 这种小数形式
  - 表内【没有】contract_type='收款'：问"一共多少份收款合同"指全表，用 SELECT COUNT(*) FROM contract_tb，不要加 type 过滤
payment_tb(付款合同台账): 列[company, project_name, contract_no, contract_name, party_a, party_b, cat1, cat2, sign_date, dept, contract_amount, net_amount, tax_amount, paid_amount, unpaid_amount]
  - 该表全表就是"物业板块"的付款合同，问题里出现"物业板块"时【不要】做任何板块过滤
  - 项目过滤: project_name, 需按公司: company
fin_report_tb(财务报表指标): 列[item, row_no, month_amount, ytd_amount, prev_ytd_amount, report_month]
  - 月份过滤: report_month='202608'; 本月数=month_amount, 本年累计=ytd_amount, 上年同期=prev_ytd_amount
  - 存量/期间指标(资产总额/负债/所得税/税费等)数值多在 ytd_amount,month_amount 常为空：取这类指标优先用 ytd_amount
contract_main_tb(合同台账主表): 列[contract_no, contract_name, project_name, company, contract_type, contract_amount, sign_date, settlement_amount, paid_amount, payable_unpaid, received_amount, receivable_unpaid, handler, dept, change_count]
  - 项目过滤: project_name; 合同编号过滤: contract_no; 合同变更次数合计: change_count
contract_change_tb(合同台账-变更阶段子表): 列[contract_no, change_no, change_date, changed, reason, change_amount, new_amount]
  - 变更后合同金额看 new_amount; 变更次数 = COUNT(*) 或主表 change_count
contract_party_tb(合同台账-相对方子表): 列[contract_no, party_name, party_role]
contract_acceptance_tb(合同台账-验收阶段子表): 列[contract_no, acceptance_unit, acceptor, acceptance_date]
contract_pay_stage_tb(合同台账-付款阶段子表): 列[contract_no, pay_date, pay_amount, pay_doc_no]
  - 付款阶段累计支付金额 = SUM(pay_amount)
contract_receive_stage_tb(合同台账-收款阶段子表): 列[contract_no, receive_date, receive_amount, receive_doc_no]
  - 主子表全部通过 contract_no 关联
规则：
1. 仅 SELECT;禁止 INSERT/UPDATE/DELETE/DROP/ALTER/分号
2. 表名和列名必须与上方【完全一致】，不允许改名或臆造列；列名只有上方列出这些
3. 问题提到"天晟/天晟有线/有线"这类公司名时，在 contract_tb 中忽略公司过滤(contract_tb 全表就是天晟的)
4. 问资产总额/负债/税费/所得税等存量指标时，取 ytd_amount(month_amount 常为空)
5. 问"最高/最大/前N名"排名类问题：用 ORDER BY <金额列> DESC LIMIT N,【禁止】加其它 WHERE 过滤条件
6. 问"合计/一共/总共/累计/付了多少钱/税额多少"等汇总类问题：必须用 SUM/COUNT 聚合，【禁止】只 SELECT 明细列
7. WHERE 里的实体名称(项目名/公司名/合同名)必须完整复制问题原文，【禁止】省略"项目/公司/平台"等后缀字
8. 多表关联必须用 JOIN ... ON 并用【完整表名.列名】引用(如 contract_main_tb.contract_no),【禁止】使用表别名(a/b 等)和未限定列名
9. 合同台账主子表通过 contract_no 关联;问变更用 contract_change_tb 或主表 change_count,问验收/付款/收款用对应阶段子表,并 JOIN contract_main_tb 按 project_name 过滤
10. contract_main_tb.project_name 标准值只有：滨海应急指挥平台 / 临港智慧停车项目 / 国资大厦弱电改造项目 / 智慧园区综合管理平台 / 天晟大楼租赁;问题说"滨海应急指挥平台项目"时过滤值用 '滨海应急指挥平台'(以标准值为准,不要自行加"项目"后缀)
11. 问"某项目累计/目前付了多少钱/款"且【未提】合同/阶段/台账/变更/验收时：用 payment_tb 的 SUM(paid_amount) 按 project_name 过滤(如"临港智慧停车项目目前付了多少钱")；只有明确提到"某合同/付款阶段/收款阶段"时，才用 contract_pay_stage_tb / contract_receive_stage_tb 关联合同台账主子表"""
gen_sql_prompt = ChatPromptTemplate.from_messages([
    ('system', NL2SQL_SYS),
    few_shot,                                            # few-shot 块整体注入
    ('human', '{history_block}{slots_block}\n问题:{question}\n{retry_note}答：'),
])
gen_sql_chain = gen_sql_prompt | llm | StrOutputParser()
rag_prompt = ChatPromptTemplate.from_messages([
    ('system', """你是一位企业财务制度专家。基于以下真实业务口径回答问题，回答需专业、分条：
【参考语料】
{context}"""),
    ('human', '{history_block}问题：{question}\n'),
])
rag_chain = rag_prompt | llm | StrOutputParser()
embeddings = OllamaEmbeddings(model=EMBED_MODEL, base_url=OLLAMA, client_kwargs={'timeout': 30.0})
try:
    store = FAISS.load_local('rag_index', embeddings,
                             allow_dangerous_deserialization=True)
    VECTOR_OK = True
except Exception:
    store = None
    VECTOR_OK = False
chat_chain = (
    ChatPromptTemplate.from_template('你是财务智能助手，简短友好回答。涉及具体金额/合同/项目数据时不要编造数字，可直接引导用户提出数据查询问题。\n{history_block}问题：{question}')
    | llm
    | StrOutputParser()
    )

_FIN_KEYWORDS_SQL = ['金额','税额','合同','已付','未付','税率','税','项目','合计','多少','累计','收入','成本','资产','负债','本月','本年','报表','汇总']
_FIN_KEYWORDS_RAG = ['签证','结算','确认','规则','流程','办法','制度','口径','区别','为什么','如何','要求','审批','依据','规范','发票','指标','哪些','报告','健康度','看什么','包含','构成']
def _rule_fallback_intent(q: str) -> str:
    rag_hit = sum(1 for kw in _FIN_KEYWORDS_RAG if kw in q
                  )
    sql_hit = sum(1 for kw in _FIN_KEYWORDS_SQL if kw in q
                  )
    if rag_hit > sql_hit:
        return 'rag'
    if sql_hit > 0:
        return 'sql'
    return 'chat'
_OBVIOUS_CHAT = ('你好','您好','hi','hello','在吗','谢谢','多谢','你是谁','你能做什么','你会什么')
def _is_obvious_chat(q: str) -> bool:
    # 规则硬过滤：明显打招呼/身份询问，无歧义，省一次 LLM 调用
    s = q.strip().lower().rstrip('？?！!。.~')
    return len(s) <= 12 and any(s == w or s.startswith(w) for w in _OBVIOUS_CHAT)
def _classify_intent(q: str) -> str:
    # LLM 枚举分类为主；规则只做"明显闲聊硬过滤 + 异常兜底"。
    # 不再用 LLM 自报 confidence 当阈值——小模型置信度校准差，不可靠。
    if _is_obvious_chat(q):
        return 'chat'
    try:
        o = intent_llm.invoke(
            f"你是财务问答系统的意图分类器，判断用户问题走哪条路：\n"
            f"- sql  : 查具体数据/金额/汇总/查询类（如合同金额、税额、已付款、三表数字）\n"
            f"- rag  : 问制度/规则/流程/口径类（如签证确认、结算规则、报表口径）\n"
            f"- chat : 闲聊/打招呼/与财务无关\n"
            f"问题：{q}")
        intent = o.get('intent','') if isinstance(o,dict) else getattr(o,'intent','')
        if intent in ('rag','sql','chat'):
            return intent
    except Exception:
        pass
    return _rule_fallback_intent(q)
_QUARTER_CN = {'一':'1','二':'2','三':'3','四':'4'}
_SLOT_LABEL = {'quarter':'季度(source_month)','contract_type':'合同类型(contract_type)',
               'company':'公司','report_month':'报表月份(report_month)'}
def _extract_slots(q: str, prev: dict) -> dict:
    # 轻量实体槽位：从当前问题抽取，覆盖上一轮同名槽位，其余继承
    s = dict(prev or {})
    m = re.search(r'(20\d{2})\s*年?\s*(?:第)?([一二三四1-4])\s*季度', q)
    if m:
        s['quarter'] = f"{m.group(1)}Q{_QUARTER_CN.get(m.group(2), m.group(2))}"
    for t in ('服务','施工','租赁','购销','承揽','融资','借款'):
        if t in q:
            s['contract_type'] = t
            break
    if '天晟' in q:
        s['company'] = '天晟'
    m2 = re.search(r'(20\d{2})\s*年\s*(\d{1,2})\s*月', q)
    if m2:
        s['report_month'] = f"{m2.group(1)}{int(m2.group(2)):02d}"
    return s
def _is_followup(q: str) -> bool:
    # 追问/省略句才继承槽位，完整新问题不继承（避免无关槽位污染）
    return ('那' in q) or q.rstrip('？?').endswith('呢') or ('还有' in q) or ('换成' in q)
def _slots_block(state: FinanceState) -> str:
    s = state.get('slots') or {}
    if not s or not _is_followup(state.get('question','')):
        return ''
    parts = [f"{_SLOT_LABEL.get(k,k)}={v}" for k,v in s.items()]
    return ('上下文槽位（前几轮继承，当前问题已提到的以当前为准）：' + '，'.join(parts) +
            '\n这是追问/省略句，请继承上述槽位补全过滤条件，只替换当前问题明确改动的部分。\n')
def _turn_record(state: FinanceState, answer) -> dict:
    # 每轮在终点节点落一条完整记录（问题+意图+答案摘要），供下一轮指代消解
    return {'history':[{'q':state.get('question',''),'intent':state.get('intent',''),
                        'a':str(answer)[:120]}]}
def classify(state:FinanceState)-> dict:
    q = state['question']
    slots = _extract_slots(q, state.get('slots'))
    # 审批类问题直接走确定性规则（省一次 LLM 调用，高并发下更快、且 Ollama 不可用也能答）
    from approval_rules import parse_approval_question
    if parse_approval_question(q):
        return {'intent': 'rule', 'slots': slots}
    intent = _classify_intent(q)
    # 省略式追问（那…呢）+ 上一轮是 sql → 强制走 sql（除非本轮明显在问制度口径）
    # （LLM 对无"多少/合计"信号词的省略句会偶发漂到 rag/chat，用确定性规则兜住）
    if intent != 'sql' and _is_followup(q):
        hist = state.get('history') or []
        if hist and hist[-1].get('intent') == 'sql' and \
                not any(k in q for k in ('制度', '规则', '流程', '为什么', '如何', '办法', '规范', '口径', '区别')):
            intent = 'sql'
    return {'intent': intent, 'slots': slots}
def route_intent(state: FinanceState) -> str:
    return state['intent']


# ---- 澄清节点：sql 路里"既无时间、又无对象"的泛问（如"付了多少钱？"）→ 反问补齐，不硬猜 ----
_CLARIFY_TIME_RE = re.compile(r'(季度|月|年|Q[1-4]|今天|本周|本月|本年|去年|上季)')
_CLARIFY_ENTITY_RE = re.compile(r'(项目|平台|合同|公司|板块|物业|天晟|滨海|临港|哪个|哪家|哪些|所有|全部|前\s*\d)')


def _needs_clarify(state: FinanceState) -> bool:
    s = state.get('slots') or {}
    if s.get('quarter') or s.get('report_month') or s.get('company') or s.get('contract_type'):
        return False
    q = state.get('question', '')
    if _CLARIFY_TIME_RE.search(q) or _CLARIFY_ENTITY_RE.search(q):
        return False
    return True


def clarify_node(state: FinanceState) -> dict:
    ans = '你想查哪部分数据？请补充一下时间范围（如 2026年二季度 / 2026年8月）或对象（项目名 / 合同类型）。'
    return {'answer': ans, 'source': '澄清追问', 'sql': '', **_turn_record(state, ans)}


def route_after_classify(state: FinanceState) -> str:
    # 审批类问题（谁审批/审批链）：走确定性规则引擎，不让 LLM 猜审批链
    from approval_rules import parse_approval_question
    if parse_approval_question(state.get('question', '')):
        return 'rule'
    if state.get('intent') == 'sql' and _needs_clarify(state):
        return 'clarify'
    return state['intent']


def approval_node(state: FinanceState) -> dict:
    """审批流规则节点：槽位（支出类型/金额/单据/单位）→ 确定性审批链"""
    from approval_rules import parse_approval_question, resolve_approval
    info = parse_approval_question(state.get('question', ''))
    ans = resolve_approval(info or {})
    rec = _turn_record(state, ans)
    rec['history'][0]['intent'] = 'rule'   # 审批走确定性规则，意图标签与来源保持一致
    return {'intent': 'rule', 'answer': clamp(ans), 'source': '审批规则引擎', 'sql': '', **rec}
def _history_block(state:FinanceState,n: int =2) -> str:
    h=state.get('history') or []
    if not h:
        return ''
    lines = [f"用户: {it.get('q','')}\n助手: {it.get('a','')}" for it in h[-n:]]
    return '对话历史（上几轮问答）：\n' + '\n'.join(lines) + '\n'
# 静态话术保底：向量检索失败/空召回时的固定兜底句（不是对语料的关键词检索）
_STATIC_FALLBACK_RULES = [
    ('签证', '对甲签证采用三方确认（甲方 / 乙方 / 监理方）共同确认工程量，避免签证金额争议。'),
    ('过程结算', '过程结算按已完成工程量阶段性计量付款；最终结算待工程全部完工验收合格后进行。'),
    ('结算', '收款合同按客户回款结算；付款合同按合同进度付款，先票后付 / 先款后付以协议约定为准。'),
    ('税金', '合同税金 = 不含税价款 × 适用税率（增值税）。'),
    ('发票', '发票管理须合规，业务应与票据一致，先票后付以防范税务风险。'),
]
def static_fallback(q: str) -> str:
    for kw,txt in _STATIC_FALLBACK_RULES:
        if kw  in q:
            return txt
    return '制度知识库暂不可用，请稍后重试或换种问法。'
def clamp(o,limit=4000):
    s= str(o)
    return s if len(s) <= limit else s[:limit] + '…[输出过长已截断]'
# ---- 混合检索：FAISS 向量(语义) + BM25 字符二元组(关键词) → RRF 融合 ----
# 设计：任一路失效不拖垮另一路；RRF 无需分数归一化（两路分数量纲不同）
from rag_corpus import CORPUS as _RAG_CORPUS


def _bigrams(s: str) -> list:
    s = re.sub(r'\s+', '', s or '')
    return [s[i:i + 2] for i in range(len(s) - 1)] if len(s) > 1 else ([s] if s else [])


class _BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.docs = docs
        self.k1, self.b = k1, b
        self.toks = [_bigrams(d) for d in docs]
        self.N = len(docs)
        self.avgdl = (sum(len(t) for t in self.toks) / max(self.N, 1)) or 1.0
        self.df = {}
        for t in self.toks:
            for w in set(t):
                self.df[w] = self.df.get(w, 0) + 1

    def scores(self, q: str):
        qt = _bigrams(q)
        out = []
        for t in self.toks:
            tf = {}
            for w in t:
                tf[w] = tf.get(w, 0) + 1
            dl = len(t) or 1
            sc = 0.0
            for w in qt:
                if w not in tf:
                    continue
                idf = math.log(1 + (self.N - self.df.get(w, 0) + 0.5) / (self.df.get(w, 0) + 0.5))
                sc += idf * (tf[w] * (self.k1 + 1)) / (
                    tf[w] + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            out.append(sc)
        return out


_bm25 = _BM25([c['text'] for c in _RAG_CORPUS]) if _RAG_CORPUS else None
_RRF_K = 60
# 领域加权：语料混装「财务制度 + 项目云手册」后按问句信号词偏好对应域（命中域 ×1.0，跨域 ×0.6）
_PROJECT_DOMAIN_HINTS = ('项目云', '项目立项', '项目周报', '项目健康', '健康度', '项目计划', '项目资源',
                         '项目收尾', '项目决算', '项目结项', '转资转固', '项目风险', '项目前期',
                         '项目文档', '项目进度', '项目预算', '全面预算', '智能助理', '智能项目',
                         '项目经理', 'PMO', '里程碑', '项目验收', '项目工时')


def _query_domain(q: str) -> str:
    return '项目云手册' if any(k in q for k in _PROJECT_DOMAIN_HINTS) else '财务制度'


def _meta_domain(meta: dict) -> str:
    return meta.get('domain') or ('项目云手册' if '项目云' in (meta.get('source') or '') else '财务制度')


def _hybrid_search(q: str, k: int = 4):
    """向量 topN + BM25 topN → RRF 融合（按问句领域加权）→ [(text, meta, rrf_score)]"""
    want = _query_domain(q)
    vec_rank = []
    if VECTOR_OK and store is not None:
        try:
            docs = store.similarity_search(q, k=max(k * 2, 8))
            vec_rank = [(d.page_content, {'source': (d.metadata or {}).get('source', ''),
                                          'topic': (d.metadata or {}).get('topic', ''),
                                          'domain': (d.metadata or {}).get('domain', '')}) for d in docs]
        except Exception:
            vec_rank = []
    bm_rank = []
    if _bm25 is not None:
        sc = _bm25.scores(q)
        for i in sorted(range(len(sc)), key=lambda i: -sc[i])[:max(k * 2, 8)]:
            if sc[i] > 0:
                c = _RAG_CORPUS[i]
                bm_rank.append((c['text'], {'source': c.get('source', ''), 'topic': c.get('topic', ''),
                                            'domain': _meta_domain({'source': c.get('source', '')})}))
    fused = {}
    for rank, (text, meta) in enumerate(vec_rank):
        w = 1.0 if _meta_domain(meta) == want else 0.6
        fused.setdefault(text[:40], [text, meta, 0.0])[2] += w / (_RRF_K + rank + 1)
    for rank, (text, meta) in enumerate(bm_rank):
        w = 1.0 if _meta_domain(meta) == want else 0.6
        fused.setdefault(text[:40], [text, meta, 0.0])[2] += w / (_RRF_K + rank + 1)
    ranked = sorted(fused.values(), key=lambda x: -x[2])
    return ranked[:k]


def _rewrite_for_retrieval(state: FinanceState) -> str:
    """多轮追问的检索改写（Query 改写）：规则拼上一轮问题补全指代，只用于检索不改写用户原问题"""
    q = state.get('question', '')
    if not _is_followup(q):
        return q
    h = state.get('history') or []
    prev_q = h[-1].get('q', '') if h else ''
    return f'{prev_q} {q}'.strip() if prev_q else q


def retrieve(q: str, k: int = None) -> list:
    """检索两阶段：混合召回（向量+BM25→RRF）+ 领域加权 → 轻量重排（reranker.rerank）"""
    k = k or RAG_TOP_K
    if not (VECTOR_OK or _bm25 is not None):
        return []
    cand = _hybrid_search(q, k=max(k * 2, 8))
    try:
        from reranker import rerank
        return rerank(q, cand, top_k=k)
    except Exception:
        return cand[:k]


def rag_answer(state:FinanceState) -> dict:
    q = state['question']
    ans = ''
    src = '静态话术保底'
    llm_failed = False
    # 层① 检索两阶段（混合召回 RRF → 轻量重排）+ 多轮追问检索改写 → LLM 生成 + 参考来源
    search_q = _rewrite_for_retrieval(state)
    hits = retrieve(search_q, k=RAG_TOP_K)
    if hits:
        try:
            context = '\n'.join(t for t, _, _ in hits)
            ans = rag_chain.invoke({'history_block': _history_block(state),
                                    'question': q, 'context': context})
            topics = []
            for _, meta, _ in hits:
                tp = meta.get('topic') or meta.get('source') or ''
                if tp and tp not in topics:
                    topics.append(tp)
            if ans.strip() and topics:
                ans = ans.rstrip() + '\n\n【参考来源】' + ' / '.join(topics[:3])
            src = 'RAG混合检索(向量+BM25)'
        except Exception:
            ans = ''
            llm_failed = True
    # 层② 静态话术保底: 层①空/异常时接（固定兜底句，非语料关键词检索）
    if not ans.strip():
        ans = static_fallback(q)
        if llm_failed:
            ans += '\n（提示：模型服务暂时不可用，请确认 Ollama 正在运行后重试）'
    return {'answer': clamp(ans), 'source': src, 'sql': '', **_turn_record(state, ans)}
def gen_sql(state:FinanceState) -> dict:
    q = state['question']
    prev_err = state.get('validation')
    retry_note = ''
    if prev_err and prev_err not in ('ok','') and state.get('retry_count',0) > 0:
        retry_note = f'上次校验失败，错误：{prev_err}。重新输出正确的 SQL。\n'
    try:
        sql = gen_sql_chain.invoke({
            'history_block': _history_block(state),
            'slots_block': _slots_block(state),
            'question':q,
            'retry_note': retry_note,
        }).strip()
        sql = re.sub(r'<think>.*?</think>','',sql,flags=re.S)
        if '```' in sql:
            sql = sql.split('```')[1] if sql.count('```') >= 2 else sql.replace('```','')
        sql = ''.join(line for line in sql.splitlines()  if not line.strip().startswith('--'))
        sql = sql.strip().rstrip(';')
        low = sql.lower()
        if 'select' in low:
            sql = sql[low.index('select'):]
    except Exception as e:
        return {'sql':'','validation': f'LLM异常（请确认 Ollama 已启动）: {e}',
                'retry_count':state.get('retry_count',0) + 1}
    return {'sql': sql,'validation':'ok',
            'retry_count': state.get('retry_count',0) + 1}
_AGG_QUESTION_RE = re.compile(r'合计|一共|总共|总计|付了多少')
_AGG_FUNC_RE = re.compile(r'\b(sum|count)\s*\(', re.I)
def validate_sql(state:FinanceState) -> dict:
    sql = state.get('sql','')
    low = sql.lower().strip()
    if not low:
        return {'validation': '模型未返回 SQL（Ollama 服务可能未启动或正在重启），请稍后重试'}
    if not low.startswith('select'):
        return {'validation': f'非 SELECT 语句，仅允许只读查询: {sql[:60]}'}
    for b in SQL_BLOCK_KEYWORDS:
        if b in low:
            return {'validation': f'包含危险关键字 {b!r}'}
    wl = check_sql_whitelist(sql)
    if wl != 'ok':
        return {'validation': wl}
    # 聚合语义校验：汇总类问法必须用 SUM/COUNT，否则判失败触发反思重试。
    # 触发词刻意不含"累计/是多少"——"本年累计是多少"是 ytd_amount 单值 lookup，不是聚合。
    if _AGG_QUESTION_RE.search(state.get('question','')) and not _AGG_FUNC_RE.search(sql):
        return {'validation': '语义校验失败:汇总类问题必须用 SUM/COUNT 聚合,当前SQL只查明细,请重写为聚合查询'}
    try:
        if 'limit' not in low:
            sql += ' LIMIT 50'
        conn = pymysql.connect(**DB)
        cur = conn.cursor()
        cur.execute('SET SESSION max_execution_time=5000')   # 查询超时护栏：单条 SQL 最多 5s
        cur.execute(sql)
        cur.fetchall()
        cur.close(); conn.close()
        return {'validation': 'ok'}
    except Exception as e:
        return {'validation': f'SQL执行失败: {str(e)[:120]}'}
def route_validate(state: FinanceState) -> str:
    if state.get('validation') == 'ok':
        return 'ok'
    if state.get('retry_count',0) >= 3:
        return 'fail'
    return 'retry'
def _relax_eq_filters(sql: str) -> str:
    # 语义回退：字符串等值过滤放宽为 LIKE 包含匹配（治实体名截断导致的精确匹配落空）
    # 注意替换串带前导空格：'=' 被整体替换，需保留列名与 LIKE 之间的分隔
    return re.sub(r"=\s*'([^']*)'", lambda m: " LIKE '%" + m.group(1) + "%'", sql)
_SQL_CACHE = {}          # 规范化 SQL -> (ts, rows, cols)：只读演示库短 TTL 缓存，降 DB 压力/延迟
_SQL_CACHE_TTL = 300
_SQL_TIMEOUT_MS = 5000


def run_sql(state:FinanceState) -> dict:
    sql = state.get('sql','')
    if 'limit' not in sql.lower():
        sql += ' LIMIT 50'
    relaxed = False
    cached = _SQL_CACHE.get(sql)
    now = time.time()
    if cached and now - cached[0] < _SQL_CACHE_TTL:
        rows, cols = cached[1], cached[2]
    else:
        conn = pymysql.connect(**DB)
        cur = conn.cursor()
        cur.execute(f'SET SESSION max_execution_time={_SQL_TIMEOUT_MS}')   # 查询超时护栏（同 validate）
        cur.execute(sql)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        # 语义自检：聚合无匹配时 MySQL 返回 1 行全 NULL（不是 0 行），语法护栏与反思重试都接不住；
        # 多为实体名截断致等值落空 → 放宽为 LIKE 重查一次（零额外 LLM 调用）
        if rows and all(v is None for r in rows for v in r):
            alt = _relax_eq_filters(sql)
            if alt != sql:
                cur.execute(alt)
                rows2 = cur.fetchall()
                if rows2 and any(v is not None for r in rows2 for v in r):
                    rows, sql, relaxed = rows2, alt, True
        cur.close(); conn.close()
        _SQL_CACHE[sql] = (now, rows, cols)
    # 放宽后仍全为 NULL（聚合值不存在匹配）→ 按 0 行诚实返回，不展示无意义表头
    if rows and all(v is None for r in rows for v in r):
        ans = '未查询到满足条件的记录。若问题带金额/条件过滤，可能查询条件过严，可放宽或换种问法。'
        return {'answer': ans, 'source': 'SQL查询0行', 'sql': sql, **_turn_record(state, ans)}
    if not rows:
        ans = '未查询到满足条件的记录。若问题带金额/条件过滤，可能查询条件过严，可放宽或换种问法。'
        return {'answer': ans, 'source':'SQL查询0行', **_turn_record(state, ans)}
    sep = '|'.join(cols)
    lines = [sep]
    for r in rows[:20]:
        lines.append('|'.join(str(x) if x is not None else '' for x in r))
    ans = '\n'.join(lines)
    src = f'SQL查询 {len(rows)} 行' + ('(模糊回退)' if relaxed else '')
    out = {'answer': clamp(ans, 6000), 'source': src, **_turn_record(state, ans)}
    if relaxed:
        out['sql'] = sql   # 回退后前端展示实际执行的 SQL
    return out

def sql_fail(state: FinanceState) -> dict:
    ans = f'无法生成有效查询，请换种问法。最近错误：{state.get("validation", "")}'
    return {'answer': ans, 'source': 'SQL-FAIL', 'sql': '', **_turn_record(state, ans)}

def chat_reply(state:FinanceState) -> dict:
    q = state['question']
    try:
        ans = chat_chain.invoke({'history_block': _history_block(state),'question': q})
    except Exception:
        ans = '你好！我是财务智能助手，可帮你查询合同/收付款/财务三表数据或了解制度口径。'
    return {'answer': clamp(ans),'source':'闲聊', 'sql': '', **_turn_record(state, ans)}
def build_graph():
    g = StateGraph(FinanceState)
    g.add_node('classify',classify)
    g.add_node('rag',rag_answer)
    g.add_node('gen_sql',gen_sql)
    g.add_node('validate',validate_sql)
    g.add_node('run_sql',run_sql)
    g.add_node('fail',sql_fail)
    g.add_node('chat',chat_reply)
    g.add_node('clarify',clarify_node)
    g.add_node('rule',approval_node)
    g.add_edge(START,'classify')
    g.add_conditional_edges('classify',route_after_classify,
                            {'rag':'rag','sql':'gen_sql','chat':'chat','clarify':'clarify','rule':'rule'})
    g.add_edge('clarify',END)
    g.add_edge('rule',END)
    g.add_edge('rag',END)
    g.add_edge('chat',END)
    g.add_edge('gen_sql','validate')
    g.add_conditional_edges('validate',route_validate,{'ok':'run_sql','retry':'gen_sql','fail':'fail'})
    g.add_edge('run_sql',END)
    g.add_edge('fail',END)
    return g.compile(checkpointer=_make_checkpointer())


def _make_checkpointer():
    # 会话检查点持久化：SqliteSaver（重启不丢多轮记忆）；不可用时退回 MemorySaver
    try:
        import os, sqlite3
        from langgraph.checkpoint.sqlite import SqliteSaver
        os.makedirs(os.path.dirname(STATE_DB) or '.', exist_ok=True)
        conn = sqlite3.connect(STATE_DB, check_same_thread=False)
        return SqliteSaver(conn)
    except Exception:
        return MemorySaver()
if __name__ == '__main__':
    app = build_graph()
    app.get_graph().print_ascii()
    print('=' * 50)
    demos = ['天晟2026年二季度有哪些服务类收款合同？税额合计多少？',
        '2026年8月资产负债表营业总收入本年累计是多少？',
        '对甲签证为什么要三方确认？',
        '你好',
        '上月提醒我财务数据有误',]
    for q in demos:
        print(f'\n>>> question: {q}')
        cfg ={'configurable': {'thread_id': 'demo-1'}}
        out = app.invoke({'question': q},config= cfg)
        print(f'[意图] {out["intent"]}')
        print(f'[来源] {out["source"]}')
        print(f'[答案] {str(out["answer"])[:400]} ')