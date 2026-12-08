#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
prototype=${AGENTCONNECT_PROTOTYPE:-"$HOME/ubs-digital-assets"}
build=$(mktemp -d)
trap 'rm -rf -- "$build"' EXIT
mkdir "$build/src" "$build/test"
cp "$prototype/contracts/src/"{DemoDeposit,LoanMarketplace}.sol "$build/src/"
cp "$here/contracts/AudienceDemo.sol" "$build/src/"
sed -E 's|"\./(AudienceDemo\|LoanMarketplace).sol"|"../src/\1.sol"|' "$here/contracts/AudienceDemo.t.sol" > "$build/test/AudienceDemo.t.sol"
ln -s "$prototype/node_modules" "$build/node_modules"
sed -e 's|src = "contracts/src"|src = "src"|' -e 's|test = "contracts/test"|test = "test"|' "$prototype/foundry.toml" > "$build/foundry.toml"
(
  cd "$build"
  if [[ ${AUDIENCE_TEST_CONTRACTS:-0} == 1 ]]; then
    "${FORGE:-forge}" test "$@" >&2
  else
    "${FORGE:-forge}" build "$@" >&2
  fi
)
python3 - "$build" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1]) / "out"
result = {}
for name in ("AudienceDemo", "DemoDeposit", "LoanMarketplace"):
    contract = json.loads((root / f"{name}.sol" / f"{name}.json").read_text())
    result[name] = {"abi": contract["abi"]}
    if name == "AudienceDemo":
        result[name]["bytecode"] = contract["bytecode"]["object"]
print(json.dumps(result))
PY
