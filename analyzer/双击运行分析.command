#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "========================================================"
echo "  抖音直播复盘系统 · Mac 一键自动分析引擎"
echo "========================================================"
echo ""

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未检测到 python3，请先安装 Python 3.10+"
  read -r -p "按回车键退出..."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[首次运行] 正在创建独立运行环境 .venv ..."
  python3 -m venv .venv
  echo "[首次运行] 正在从清华镜像源安装跨平台依赖（约 1~2 分钟，仅需一次）..."
  .venv/bin/python -m pip install -U pip -i https://pypi.tuna.tsinghua.edu.cn/simple
  .venv/bin/python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
fi

echo ""
if [ -z "$1" ]; then
  echo "正在扫描 input 文件夹中的新直播视频..."
  .venv/bin/python analyze_session.py
else
  echo "正在分析指定视频：$1"
  .venv/bin/python analyze_session.py "$1"
fi

echo ""
echo "========================================================"
echo "  全部处理结束！"
echo "  1. 压缩后的网页视频在 output_videos 文件夹，请拖进网站 upload.html (videos/)"
echo "  2. 打开 GitHub Desktop 点击 Commit -> Push，30 秒刷新全员网站"
echo "========================================================"
read -r -p "按回车键关闭窗口..."
