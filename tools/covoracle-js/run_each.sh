#!/bin/sh
# Run one process per test file.  Usage: run_each.sh WORKDIR HITS "CMD" FILE...
here=$(cd "$(dirname "$0")" && pwd); w=$1; h=$2; cmd=$3; shift 3; : > $h
cd $w && for f in "$@"; do
  R2G_OUT=$h R2G_TEST=$f NODE_OPTIONS="--require $here/probe.cjs" timeout 120 nice -n 10 $cmd $f >>$h.log 2>&1 || echo "FAIL $f"
done
