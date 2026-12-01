#!/usr/bin/env bash
# 向运行中的平台载入「选做题名册」演示场景（卷型 C：选做题 6/7/8）。
# 用法：samples/load_roster_demo.sh [BASE_URL]   默认 http://localhost:5000
#
# 载入后可在网页 http://localhost:5000/roster 点「查询」查看核对结果，
# 或用本目录的错报样例验证整笔退回：
#   curl -s -F site=site01 -F paper_type=C -F file=@report_site01_C_badtotal.csv \
#        "$BASE/api/reports"
#   curl -s -F site=site01 -F paper_type=C -F file=@report_site01_C_badpartition.csv \
#        "$BASE/api/reports"
set -euo pipefail
BASE="${1:-http://localhost:5000}"
cd "$(dirname "$0")"

echo "== 上传 C 卷对照表（卷面 1-8，其中 6/7/8 为选做题） =="
curl -sf -F paper_type=C -F file=@mapping_C.csv "$BASE/api/mappings"; echo

echo "== 录入 site01 / C 名册（3 个报名类别，共 90 名实到） =="
curl -sf -F site=site01 -F paper_type=C \
  -F roster_file=@roster_site01_C.csv "$BASE/api/rosters"; echo

echo "== site01 / C 报送（选做题 6/7/8 各 30 人，与名册可答范围匹配） =="
curl -sf -F site=site01 -F paper_type=C \
  -F file=@report_site01_C.csv "$BASE/api/reports"; echo

echo "完成。打开 $BASE/roster 查看名册与核对结果；$BASE/ 查看最新汇总。"
