#!/usr/bin/env bash
echo "--- api FilePath download 2MB range ---"
curl -sL --max-time 25 -r 0-2097151 -o /dev/null -w 'api_code:%{http_code} bytes:%{size_download} speed:%{speed_download} time:%{time_total} url:%{url_effective}\n' \
  'https://modelscope.cn/api/v1/models/BAAI/bge-m3/repo?Revision=master&FilePath=pytorch_model.bin'
echo "--- www resolve 2MB range ---"
curl -sL --max-time 25 -r 0-2097151 -o /dev/null -w 'www_code:%{http_code} bytes:%{size_download} speed:%{speed_download} time:%{time_total} url:%{url_effective}\n' \
  'https://www.modelscope.cn/models/BAAI/bge-m3/resolve/master/pytorch_model.bin'
