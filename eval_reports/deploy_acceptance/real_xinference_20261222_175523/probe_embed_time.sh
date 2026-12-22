#!/usr/bin/env bash
EVID=/mnt/c/Users/26647/Desktop/CHATBI-github/eval_reports/deploy_acceptance/real_xinference_20261222_175523
echo "--- warmup single call timing ---"
for n in 1 2; do
  curl -s -m 60 -X POST http://127.0.0.1:9997/v1/embeddings \
    -H "Content-Type: application/json" -H "Authorization: Bearer local" \
    -d '{"model":"bge-m3","input":"财务数字为什么要可追溯"}' \
    -o /tmp/e_$n.json -w "call$n http=%{http_code} time_total=%{time_total}\n"
done
echo "--- batch of 8 short texts timing ---"
curl -s -m 60 -X POST http://127.0.0.1:9997/v1/embeddings \
  -H "Content-Type: application/json" -H "Authorization: Bearer local" \
  -d '{"model":"bge-m3","input":["财务数字为什么要可追溯","对甲签证为什么要三方确认？","过程结算和最终结算有什么区别？","合同税金是怎么计算的？","为什么付款要先票后付？","部级干部住宿标准是多少？","去西藏出差伙食补助是多少？","经营性支出超过50万元需要谁审批？"]}' \
  -o /tmp/e_batch8.json -w "batch8 http=%{http_code} time_total=%{time_total}\n"
nproc; free -h | head -2
