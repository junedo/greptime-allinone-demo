#!/usr/bin/env bash
set -euo pipefail

workspace="$(cd "$(dirname "$0")/.." && pwd)"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@21}"
if [[ ! -x "$JAVA_HOME/bin/java" ]]; then
  echo 'Set JAVA_HOME to an installed JDK 21.' >&2
  exit 1
fi
version="$("$JAVA_HOME/bin/java" -version 2>&1)"
java_21='[[:space:]]version[[:space:]]"21([."+-])'
if [[ ! "$version" =~ $java_21 ]]; then
  echo 'The build requires JDK 21. Check JAVA_HOME.' >&2
  exit 1
fi
export PATH="$JAVA_HOME/bin:$PATH"
exec mvn -B -f "$workspace/pom.xml" clean verify "$@"
