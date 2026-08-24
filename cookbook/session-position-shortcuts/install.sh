#!/bin/sh
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
bin_dir=$HOME/bin
agtermctl=${AGTERMCTL:-agtermctl}
marker='# session-position-shortcuts'
end_marker='# /session-position-shortcuts'

if [ -n "${AGT_SOCKET:-}" ]; then
	keymap_json=$("$agtermctl" keymap list --json --socket "$AGT_SOCKET")
else
	keymap_json=$("$agtermctl" keymap list --json)
fi
keymap=$(printf '%s\n' "$keymap_json" | jq -er '.result.keymap.path | select(type == "string" and length > 0)')
config_dir=$(dirname -- "$keymap")

mkdir -p "$bin_dir" "$config_dir"
install -m 755 "$here/select-session-by-number.sh" "$bin_dir/agt-session-position"

tmp=$(mktemp "$config_dir/.keymap.conf.session-position.XXXXXX")
trap 'rm -f "$tmp"' EXIT HUP INT TERM

if [ -f "$keymap" ]; then
	has_end=0
	grep -Fqx "$end_marker" "$keymap" && has_end=1
	awk -v start="$marker" -v end="$end_marker" -v has_end="$has_end" '
		$0 == start { block = 1; next }
		block && has_end { if ($0 == end) block = 0; next }
		block && index($0, "command \"Session ") == 1 { next }
		block { block = 0 }
		{ print }
	' "$keymap" >"$tmp"
	chmod "$(stat -f '%Lp' "$keymap")" "$tmp"
fi

{
	printf '%s\n' "$marker"
	position=1
	while [ "$position" -le 9 ]; do
		printf 'command "Session %s" cmd+%s "$HOME/bin/agt-session-position" %s\n' \
			"$position" "$position" "$position"
		position=$((position + 1))
	done
	printf '%s\n' "$end_marker"
} >>"$tmp"

mv "$tmp" "$keymap"
trap - EXIT HUP INT TERM

printf 'installed %s and updated Cmd+1...9 in %s\n' "$bin_dir/agt-session-position" "$keymap"
