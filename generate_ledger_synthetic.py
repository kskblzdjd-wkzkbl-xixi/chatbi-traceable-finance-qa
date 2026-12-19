# -*- coding: utf-8 -*-
# 生成「合同台账主子表」合成数据（脱敏、虚构公司与金额；schema 取自行业合同台账数据字典）
# 产出 6 张表 CSV → synthetic/：主表 + 变更/相对方/验收/付款阶段/收款阶段 5 张子表
# 用法：
#   python generate_ledger_synthetic.py              # 默认 scale=1：8 份合同的演示小数据（与历史输出逐字一致）
#   python generate_ledger_synthetic.py --scale 100  # 规模数据：约 10 万行级（2.5 万份合同 + 明细子表）
# 幂等性：规模数据用固定随机种子（BASE_SEED）生成，重复跑结果完全一致（可反复重放/对账）
import argparse
import csv
import os
import random
from datetime import date, timedelta

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'synthetic')
BASE_SEED = 20260101          # 固定随机种子：保证 --scale 生成结果幂等
ROWS_PER_SCALE = 250          # 每个 scale 单元追加的合同主表行数（scale=100 → 约 2.5 万份合同）

# 合同台账主表
MAIN_COLS = ['contract_no', 'contract_name', 'project_name', 'company', 'contract_type',
             'contract_amount', 'sign_date', 'settlement_amount', 'paid_amount',
             'payable_unpaid', 'received_amount', 'receivable_unpaid',
             'handler', 'dept', 'change_count']
MAIN_ROWS = [
    ['HT-2026-001', '滨海应急指挥平台施工总包合同', '滨海应急指挥平台', '天晟', '施工',
     2000000, '2026-01-15', 1950000, 800000, 1150000, 0, 0, '张工', '工程部', 2],
    ['HT-2026-002', '滨海应急指挥平台监理服务合同', '滨海应急指挥平台', '天晟', '服务',
     300000, '2026-01-20', 300000, 150000, 150000, 0, 0, '李工', '工程部', 1],
    ['HT-2026-003', '临港智慧停车设备采购合同', '临港智慧停车项目', '天晟', '购销',
     1250000, '2026-02-10', 1250000, 1250000, 0, 0, 0, '王工', '采购部', 0],
    ['HT-2026-004', '临港智慧停车施工安装合同', '临港智慧停车项目', '天晟', '施工',
     680000, '2026-02-18', 650000, 400000, 250000, 0, 0, '王工', '工程部', 1],
    ['HT-2026-005', '国资大厦弱电改造项目施工合同', '国资大厦弱电改造项目', '天晟', '施工',
     450000, '2026-03-05', 450000, 200000, 250000, 0, 0, '赵工', '工程部', 0],
    ['HT-2026-006', '国资大厦弱电改造项目设计合同', '国资大厦弱电改造项目', '天晟', '服务',
     120000, '2026-03-12', 110000, 60000, 50000, 0, 0, '钱工', '设计部', 1],
    ['HT-2026-007', '智慧园区综合管理平台运维服务合同', '智慧园区综合管理平台', '天晟', '服务',
     360000, '2026-04-01', 0, 90000, 270000, 0, 0, '孙工', '信息部', 0],
    ['HT-2026-008', '天晟大楼租赁合同（收款）', '天晟大楼租赁', '天晟', '租赁',
     240000, '2026-04-15', 0, 0, 0, 120000, 120000, '周工', '资产部', 2],
]

# 子表 1：变更阶段
CHANGE_COLS = ['contract_no', 'change_no', 'change_date', 'changed', 'reason', 'change_amount', 'new_amount']
CHANGE_ROWS = [
    ['HT-2026-001', 'BG-2026-001', '2026-02-01', '是', '工程量增加', 150000, 2150000],
    ['HT-2026-001', 'BG-2026-002', '2026-05-10', '是', '设计变更', 50000, 2200000],
    ['HT-2026-002', 'BG-2026-004', '2026-03-15', '是', '服务范围增加', 20000, 320000],
    ['HT-2026-004', 'BG-2026-003', '2026-04-02', '是', '增加附属设施', 30000, 710000],
    ['HT-2026-006', 'BG-2026-005', '2026-05-20', '是', '设计内容调整', 10000, 130000],
    ['HT-2026-008', 'BG-2026-006', '2026-06-01', '是', '租赁面积调整', 20000, 260000],
    ['HT-2026-008', 'BG-2026-007', '2026-08-01', '是', '租期调整', 0, 260000],
]

# 子表 2：相对方
PARTY_COLS = ['contract_no', 'party_name', 'party_role']
PARTY_ROWS = [
    ['HT-2026-001', '天晟建设集团', '甲方'], ['HT-2026-001', '滨海建工有限公司', '乙方'],
    ['HT-2026-002', '天晟建设集团', '甲方'], ['HT-2026-002', '诚信工程监理有限公司', '乙方'],
    ['HT-2026-003', '天晟建设集团', '甲方'], ['HT-2026-003', '智泊设备科技有限公司', '乙方'],
    ['HT-2026-004', '天晟建设集团', '甲方'], ['HT-2026-004', '滨海建工有限公司', '乙方'],
    ['HT-2026-005', '天晟建设集团', '甲方'], ['HT-2026-005', '恒通机电安装有限公司', '乙方'],
    ['HT-2026-006', '天晟建设集团', '甲方'], ['HT-2026-006', '远景建筑设计院', '乙方'],
    ['HT-2026-007', '天晟建设集团', '甲方'], ['HT-2026-007', '数智运维服务有限公司', '乙方'],
    ['HT-2026-008', '天晟建设集团', '甲方'], ['HT-2026-008', '恒泰商贸有限公司', '乙方'],
]

# 子表 3：验收阶段
ACC_COLS = ['contract_no', 'acceptance_unit', 'acceptor', 'acceptance_date']
ACC_ROWS = [
    ['HT-2026-001', '天晟集团工程部', '张工', '2026-06-30'],
    ['HT-2026-002', '天晟集团工程部', '李工', '2026-07-05'],
    ['HT-2026-003', '天晟集团采购部', '王工', '2026-06-15'],
    ['HT-2026-004', '天晟集团工程部', '王工', '2026-08-20'],
    ['HT-2026-005', '天晟集团工程部', '赵工', '2026-09-10'],
]

# 子表 4：付款阶段
PAY_COLS = ['contract_no', 'pay_date', 'pay_amount', 'pay_doc_no']
PAY_ROWS = [
    ['HT-2026-001', '2026-02-15', 300000, 'FK-2026-001'],
    ['HT-2026-001', '2026-04-15', 300000, 'FK-2026-002'],
    ['HT-2026-001', '2026-06-20', 200000, 'FK-2026-003'],
    ['HT-2026-002', '2026-03-01', 150000, 'FK-2026-004'],
    ['HT-2026-003', '2026-03-10', 600000, 'FK-2026-005'],
    ['HT-2026-003', '2026-05-10', 650000, 'FK-2026-006'],
    ['HT-2026-004', '2026-04-20', 400000, 'FK-2026-007'],
    ['HT-2026-005', '2026-05-15', 200000, 'FK-2026-008'],
    ['HT-2026-006', '2026-06-01', 60000, 'FK-2026-009'],
    ['HT-2026-007', '2026-07-01', 90000, 'FK-2026-010'],
]

# 子表 5：收款阶段
REC_COLS = ['contract_no', 'receive_date', 'receive_amount', 'receive_doc_no']
REC_ROWS = [
    ['HT-2026-008', '2026-05-01', 60000, 'SK-2026-001'],
    ['HT-2026-008', '2026-07-01', 60000, 'SK-2026-002'],
]


def write_csv(name, cols, rows):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name + '.csv')
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    print(f'  [write] {path}  {len(rows)} 条')


# ---- 规模数据扩样：在基准 8 份合同之上按固定种子追加合同与明细（幂等）----
_PROJECTS = ['滨海应急指挥平台', '临港智慧停车项目', '国资大厦弱电改造项目',
             '智慧园区综合管理平台', '天晟大楼租赁']
_TYPES = ['施工', '服务', '购销', '租赁']          # 与主表演示数据保持同一枚举
_DEPTS = ['工程部', '采购部', '设计部', '信息部', '资产部']
_HANDLERS = ['张工', '李工', '王工', '赵工', '钱工', '孙工', '周工']
_SUPPLIERS = ['滨海建工有限公司', '智泊设备科技有限公司', '恒通机电安装有限公司',
              '远景建筑设计院', '数智运维服务有限公司', '恒泰商贸有限公司']
_TYPE_SUFFIX = {'施工': '施工合同', '服务': '服务合同', '购销': '设备采购合同', '租赁': '租赁合同'}


def _money(v: float) -> float:
    """金额统一保留 2 位小数（与 DECIMAL(18,2) 对齐，避免浮点尾差）"""
    return round(v, 2)


def _gen_scale_rows(scale: int):
    """生成规模数据：返回 {表名: (列名, 行列表)}；scale<=1 时原样返回爬好的基准行

    分布约束（让规模数据仍可被业务问题命中）：
      - 项目名/合同类型/部门/经办人取有限枚举，保持维度基数稳定（聚合结果可解释）；
      - 合同金额 10 万~300 万三角分布（中间区间更密，贴近真实长尾）；
      - 结算金额 = 合同额 × 0.90~1.00；已付 ≤ 结算额；应付未付 = 结算额 − 已付；
      - 租赁合同才有收款阶段（应收未收 = 合同额 − 已收）；
      - 变更次数 0~2 次，变更金额为合同额 2%~12%，变更后金额累加。
    """
    if scale <= 1:
        return {
            'contract_main': (MAIN_COLS, MAIN_ROWS),
            'contract_change': (CHANGE_COLS, CHANGE_ROWS),
            'contract_party': (PARTY_COLS, PARTY_ROWS),
            'contract_acceptance': (ACC_COLS, ACC_ROWS),
            'contract_pay_stage': (PAY_COLS, PAY_ROWS),
            'contract_receive_stage': (REC_COLS, REC_ROWS),
        }

    rng = random.Random(BASE_SEED)
    extra = (scale - 1) * ROWS_PER_SCALE
    main = [list(r) for r in MAIN_ROWS]          # 基准 8 份合同原样保留在头部（锚点稳定）
    change = [list(r) for r in CHANGE_ROWS]
    party = [list(r) for r in PARTY_ROWS]
    acceptance = [list(r) for r in ACC_ROWS]
    pay_stage = [list(r) for r in PAY_ROWS]
    receive = [list(r) for r in REC_ROWS]
    change_seq = len(CHANGE_ROWS)
    pay_seq = len(PAY_ROWS)
    rec_seq = len(REC_ROWS)
    base_day = date(2026, 1, 1)

    for i in range(extra):
        no = f'HT-2026-{i + 101:05d}'
        ptype = rng.choice(_TYPES)
        project = rng.choice(_PROJECTS)
        area = project.replace('项目', '').replace('平台', '')
        amount = _money(rng.triangular(100000, 3000000, 900000))
        settled = _money(amount * rng.uniform(0.90, 1.00))
        paid = _money(settled * rng.uniform(0.0, 1.0))
        is_receive = ptype == '租赁'
        received = _money(amount * rng.uniform(0.0, 0.8)) if is_receive else 0.0
        change_cnt = rng.choice([0, 0, 0, 1, 1, 2])
        sign = base_day + timedelta(days=rng.randint(0, 240))
        main.append([no, f'{area}{_TYPE_SUFFIX[ptype]}', project, '天晟', ptype,
                     amount, sign.isoformat(), settled, paid,
                     _money(settled - paid), received,
                     _money(amount - received) if is_receive else 0.0,
                     rng.choice(_HANDLERS), rng.choice(_DEPTS), change_cnt])

        # 变更阶段：按 change_cnt 逐次累加变更后金额
        new_amount = amount
        for _ in range(change_cnt):
            seq_no = change_seq + 1
            delta = _money(amount * rng.uniform(0.02, 0.12))
            new_amount = _money(new_amount + delta)
            cdate = sign + timedelta(days=rng.randint(10, 150))
            change.append([no, f'BG-2026-{seq_no:05d}', cdate.isoformat(), '是',
                           rng.choice(['工程量增加', '设计变更', '服务范围增加', '内容调整']),
                           delta, new_amount])
            change_seq = seq_no

        # 相对方：甲方固定、乙方从供应商池里取
        supplier = rng.choice(_SUPPLIERS)
        party.append([no, '天晟建设集团', '甲方'])
        party.append([no, supplier, '乙方'])

        # 验收阶段：约一半合同有验收记录
        if rng.random() < 0.5:
            adate = sign + timedelta(days=rng.randint(60, 240))
            acceptance.append([no, f'天晟集团{rng.choice(_DEPTS)}', rng.choice(_HANDLERS),
                               adate.isoformat()])

        # 付款阶段：已付金额拆成 1~3 笔，金额合计与主表已付金额一致（便于对账校验）
        stages = rng.randint(1, 3) if paid > 0 else 0
        remain = paid
        for k in range(stages):
            seq_no = pay_seq + 1
            last = (k == stages - 1)
            part = _money(remain) if last else _money(paid / stages * rng.uniform(0.7, 1.3))
            part = min(part, remain)
            pdate = sign + timedelta(days=int(rng.randint(20, 200) * (k + 1) / stages))
            pay_stage.append([no, pdate.isoformat(), part, f'FK-2026-{seq_no:05d}'])
            remain = _money(remain - part)
            pay_seq = seq_no

        # 收款阶段：仅租赁合同，已收金额拆 2 笔
        if is_receive and received > 0:
            half = _money(received / 2)
            for k in range(2):
                seq_no = rec_seq + 1
                rdate = sign + timedelta(days=int(rng.randint(30, 180) * (k + 1) / 2))
                receive.append([no, rdate.isoformat(), half, f'SK-2026-{seq_no:05d}'])
                rec_seq = seq_no

    return {
        'contract_main': (MAIN_COLS, main),
        'contract_change': (CHANGE_COLS, change),
        'contract_party': (PARTY_COLS, party),
        'contract_acceptance': (ACC_COLS, acceptance),
        'contract_pay_stage': (PAY_COLS, pay_stage),
        'contract_receive_stage': (REC_COLS, receive),
    }


def main(argv=None) -> int:
    """命令行入口：--scale 控制规模（1=演示小数据，>1=按固定种子扩样）"""
    parser = argparse.ArgumentParser(description='生成合同台账主子表合成数据（幂等）')
    parser.add_argument('--scale', type=int, default=1,
                        help='规模倍数：1=演示小数据（默认），100≈10 万行级')
    args = parser.parse_args(argv)
    scale = max(1, args.scale)
    tables = _gen_scale_rows(scale)
    for name, (cols, rows) in tables.items():
        write_csv(name, cols, rows)
    total = sum(len(rows) for _cols, rows in tables.values())
    print(f'[完成] 合同台账主子表合成数据已生成（scale={scale}，共 {total} 行）')
    if scale > 1:
        print('       提示：规模数据覆盖了 synthetic/ 里的小数据；恢复演示数据请重跑不带 --scale 的命令')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
