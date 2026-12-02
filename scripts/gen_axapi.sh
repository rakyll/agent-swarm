#!/bin/sh
# Regenerate src/agent_swarm/axapi from the AX protos (and the Substrate proto they import).
#
#   scripts/gen_axapi.sh [path/to/ax]      # default: $AX_HOME or ~/ax
#
# Needs uv (runs grpcio-tools without installing it) and the Substrate module in the Go
# module cache (`go mod download` in the ax checkout). The generated files import each
# other relatively, so the package works wherever agent_swarm is.
set -eu

ax="${1:-${AX_HOME:-$HOME/ax}}"
here="$(cd "$(dirname "$0")/.." && pwd)"
dst="$here/src/agent_swarm/axapi"
sub_version="$(awk '$1 == "go.ate.dev/substrate" {print $2}' "$ax/go.mod")"
sub="$(go env GOMODCACHE)/go.ate.dev/substrate@$sub_version"
[ -f "$sub/api/ateapi/v1/ateapi.proto" ] || { echo "missing $sub; run 'go mod download' in $ax" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
uvx --from 'grpcio-tools==1.81.*' python -m grpc_tools.protoc -I "$ax" -I "$sub" \
  --python_out="$tmp" --pyi_out="$tmp" "$ax"/pkg/apis/v1alpha1/*.proto "$sub/api/ateapi/v1/ateapi.proto"

rm -f "$dst"/*_pb2.py "$dst"/*_pb2.pyi
mkdir -p "$dst"
for f in "$tmp"/pkg/apis/v1alpha1/* "$tmp"/api/ateapi/v1/*; do
  sed -E 's/^from (pkg\.apis\.v1alpha1|api\.ateapi\.v1) import /from . import /' "$f" > "$dst/$(basename "$f")"
done
echo "generated $(ls "$dst"/*_pb2.py | wc -l | tr -d ' ') modules in $dst (ax $(git -C "$ax" rev-parse --short HEAD), substrate $sub_version)"
