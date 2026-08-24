#!/bin/sh
set -eu

AGTERMCTL=${AGTERMCTL:-agtermctl}
position=${1:-}
window=${AGT_WINDOW_ID:-active}

case $position in
	[1-9]) ;;
	*)
		printf 'usage: %s 1..9\n' "${0##*/}" >&2
		exit 2
		;;
esac

agt() {
	if [ -n "${AGT_SOCKET:-}" ]; then
		"$AGTERMCTL" "$@" --socket "$AGT_SOCKET"
	else
		"$AGTERMCTL" "$@"
	fi
}

snapshot=$(agt tree --json --window "$window") || exit 1
id=$(printf '%s' "$snapshot" | jq -r --argjson position "$position" '
    .result.tree as $tree
    | [if $tree.sidebarMode == "flagged" then
         $tree.workspaces[].sessions[] | select(.flagged == true)
       elif $tree.workspaceFilter == true then
         $tree.workspaces[] | select(.focused == true) | .sessions[]
       else
         $tree.workspaces[].sessions[]
       end][$position - 1].id // empty
') || exit 1

# A missing position is deliberately quiet: this script normally runs behind a key chord.
[ -n "$id" ] || exit 0
agt session select --target "$id" --window "$window" >/dev/null
