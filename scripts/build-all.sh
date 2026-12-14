#!/usr/bin/env bash
set -euo pipefail

workspace="$(cd "$(dirname "$0")/.." && pwd)"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@21}"
if [[ ! -x "$JAVA_HOME/bin/java" ]]; then
  echo '请将 JAVA_HOME 指向已安装的 JDK 21。' >&2
  exit 1
fi
version="$("$JAVA_HOME/bin/java" -version 2>&1)"
java_21='[[:space:]]version[[:space:]]"21([."+-])'
if [[ ! "$version" =~ $java_21 ]]; then
  echo '构建需要 JDK 21；请检查 JAVA_HOME。' >&2
  exit 1
fi
export PATH="$JAVA_HOME/bin:$PATH"
exec mvn -B -f "$workspace/pom.xml" clean verify "$@"
