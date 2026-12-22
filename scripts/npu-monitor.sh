#!/bin/sh
# 将键值格式的 `npu-smi info -t usages` 输出转换为 web 端可解析的管道表格。
# 适用于 Ascend910 等输出为 "Key : Value" 格式的 npu-smi 版本。
# 并行采集各 NPU (后台 + wait): 全量 16 卡约 1-2s, 避免被外层 timeout 中途截断导致部分卡缺失。
# 安装: cp scripts/npu-monitor.sh /usr/local/bin/npu-monitor.sh && chmod +x /usr/local/bin/npu-monitor.sh
# 依赖: npu-smi (CANN toolkit), awk, mktemp, timeout
echo "| NPU-ID | AICore(%) | HBM-Usage(MB) |"
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT INT TERM
i=0
for n in $(npu-smi info -l 2>/dev/null | awk '/NPU ID[[:space:]]*:/{print $NF}'); do
  out="$TMP/$(printf '%02d' "$i").txt"
  timeout 8 npu-smi info -t usages -i "$n" 2>/dev/null | awk -v npu="$n" '
    /Aicore Usage Rate/ {ac=$NF}
    /HBM Usage Rate/ {hu=$NF}
    /HBM Capacity/ {hc=$NF}
    /Chip ID/ {id=npu*2+$NF; used=int(hc*hu/100); printf "| %d | %s | %d / %d |\n", id, ac, used, hc}
  ' > "$out" &
  i=$((i + 1))
done
wait
cat "$TMP"/*.txt
