#!/bin/sh
set -eu
export OPENSPEC_TELEMETRY=0
exec npm exec --yes --package=@fission-ai/openspec@1.16.0 -- openspec "$@"
