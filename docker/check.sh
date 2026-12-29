#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
oj="http://127.0.0.1:${OJ_PORT:-8080}"
agent="http://127.0.0.1:${OJ_AGENT_PORT:-8090}"
curl -fsS --max-time 15 "$oj/" >/dev/null
curl -fsS --max-time 15 "$oj/api/announcements" | python3 -c 'import json,sys; json.load(sys.stdin)'
curl -fsS --max-time 15 "$agent/api/agent/health" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d); assert all(d[k] for k in ("ok","mysql","postgres","milvus"))'
docker compose -f docker/compose.yaml exec -T oj sh -ec '
  python3 -I -S -B -c "assert 1+2 == 3"
  javac -version
  java -version
  dir=$(mktemp -d)
  trap "rm -f $dir/test; rmdir $dir" EXIT
  echo "int main(){return 0;}" | g++ -std=c++17 -x c++ - -o "$dir/test"
  "$dir/test"
' </dev/null
echo "MioOJ checks passed"
