#!/bin/bash
# macOS/Linux: the XDK's cl.exe under Wine, as match.py calls XBOX_CL (C++ repo SETUP.md's xbox-cl), with this Mac's paths
# turned into Windows ones (Z:\...). config.compile_env sets LSC4_CL (the checked copy of cl.exe), LSC4_WINE (CrossOver's
# wine, or one you installed), LSC4_BOTTLE (CrossOver's bottle for it), INCLUDE, TMP and TEMP.
win() { local p="$1"; [ "${p:0:1}" = / ] || p="$PWD/$p"; printf 'Z:%s' "${p//\//\\}"; }
export WINEDEBUG=${WINEDEBUG:--all}
export INCLUDE="$(win "$INCLUDE")" TMP="$(win "$TMP")" TEMP="$(win "$TEMP")"
args=()
for a in "$@"; do
  case "$a" in
    /Fo*|/Fa*|/Fe*|/Fd*) args+=("${a:0:3}$(win "${a:3}")") ;;
    *) if [ -e "$a" ]; then args+=("$(win "$a")"); else args+=("$a"); fi ;;
  esac
done
# Wine's output goes to files of this run's own, never to the caller's pipes: the first compile starts wineserver and
# Wine's services, which stay on and would hold those pipes open, so match.py would wait for them forever (sandbox.sh).
d=$(mktemp -d "${TMPDIR:-/tmp}/xbox-cl.XXXXXX") || exit 1
trap 'rm -rf "$d"' EXIT
bottle=(); [ -n "$LSC4_BOTTLE" ] && bottle=(--bottle "$LSC4_BOTTLE")
"$LSC4_WINE" "${bottle[@]}" "$LSC4_CL" "${args[@]}" </dev/null >"$d/out" 2>"$d/err"
rc=$?
cat "$d/out"; cat "$d/err" >&2
exit $rc
