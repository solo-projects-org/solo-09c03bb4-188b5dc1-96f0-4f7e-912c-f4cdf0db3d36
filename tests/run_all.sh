#!/usr/bin/env bash
# 运行全部端到端自测（无需 pytest）：基线流程 57 项 + 名册功能 96 项断言。
set -euo pipefail
cd "$(dirname "$0")/.."
echo "########## 基线平台流程 tests/test_flow.py ##########"
python3 tests/test_flow.py
echo
echo "########## 名册核对功能 tests/test_roster.py ##########"
python3 tests/test_roster.py
