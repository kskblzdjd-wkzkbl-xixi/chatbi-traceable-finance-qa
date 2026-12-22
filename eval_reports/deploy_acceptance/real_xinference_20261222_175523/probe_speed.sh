#!/usr/bin/env bash
echo "--- modelscope bge-m3 file sizes ---"
curl -s --max-time 20 'https://modelscope.cn/api/v1/models/BAAI/bge-m3/repo/files?Revision=master&Root=' \
  | /home/wsl/chatbi-vllm/bin/python -c "import sys,json; d=json.load(sys.stdin); [print(f['Path'], f['Size'], f['Type']) for f in d['Data']['Files']]"
echo "--- modelscope speed test (2MB range) ---"
curl -sL --max-time 20 -r 0-2097151 -o /dev/null -w 'ms_code:%{http_code} bytes:%{size_download} speed:%{speed_download} time:%{time_total}\n' \
  'https://modelscope.cn/models/BAAI/bge-m3/resolve/master/model.safetensors'
echo "--- hf-mirror speed test (2MB range) ---"
curl -sL --max-time 20 -r 0-2097151 -o /dev/null -w 'hf_code:%{http_code} bytes:%{size_download} speed:%{speed_download} time:%{time_total}\n' \
  'https://hf-mirror.com/BAAI/bge-m3/resolve/main/model.safetensors'
