import hashlib
import json
import os
import time
from collections import Counter

from rag_corpus import CORPUS, domain_of
from langchain_ollama import OllamaEmbeddings
from langchain_community.vectorstores import FAISS
emb = OllamaEmbeddings(model='bge-m3',base_url='http://127.0.0.1:11434')
texts = [c['text'] for c in CORPUS]
metas = [{'source': c['source'],'topic': c['topic'],'domain': domain_of(c)} for c in CORPUS]
print(f'正在向量化 {len(texts)} 段语料（首次较慢，勿中断）...')
store = FAISS.from_texts(texts,emb,metadatas=metas)
store.save_local('rag_index')
# 索引清单（数据版本管理）：语料数量/内容指纹/构建时间/领域分布，可追溯索引与语料是否一致
index_meta = {'count': len(texts),
              'corpus_hash': hashlib.sha256(''.join(texts).encode('utf-8')).hexdigest()[:16],
              'embed_model': 'bge-m3',
              'built_at': time.strftime('%Y-%m-%d %H:%M:%S'),
              'domains': dict(Counter(m['domain'] for m in metas))}
with open(os.path.join('rag_index', 'index_meta.json'), 'w', encoding='utf-8') as f:
    json.dump(index_meta, f, ensure_ascii=False, indent=2)
print('已保存 rag_index/ 索引；清单:', index_meta)
probes = [
    ("合同变更了钱怎么算？", "签证/变更"),
    ("甲方拖着不确认工程量怎么办？", "三方确认"),
    ("哪些付款必须领导签字才能走？", "签证/审批"),
    ("怎么防止对方虚开发票？", "发票管理"),
    ("为什么总价对不上不含税的数？", "税金计算"),
]
for q, expect in probes:
    hits = store.similarity_search_with_score(q,k=3)
    print(f'\n[刁钻题] {q} (应命中：{expect})')
    for i,(doc,score) in enumerate(hits,1):
        print(f"  top{i}: {doc.metadata['topic']} | 得分{score:.3f} | {doc.page_content[:40]}...")


