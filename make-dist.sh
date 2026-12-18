#!/bin/bash
# Builds dist/agent-tracker-<VERSION>.tgz from the committed HEAD (R-INS-94 to R-INS-96).
set -eu
cd "$(dirname "$0")"

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "commit your changes first" >&2
    exit 1
fi

version=$(tr -d '[:space:]' < VERSION)
name=agent-tracker-$version
mkdir -p dist
git archive --format=tar.gz --prefix="$name/" -o "dist/$name.tgz" HEAD
echo "dist/$name.tgz"
