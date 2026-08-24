#!/bin/sh
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
bin_dir=$HOME/bin
config_dir=$HOME/.config/agterm
keymap=$config_dir/keymap.conf
marker='# session-position-shortcuts'

mkdir -p "$bin_dir" "$config_dir"
install -m 755 "$here/select-session-by-number.sh" "$bin_dir/agt-session-position"
touch "$keymap"

if grep -Fqx "$marker" "$keymap"; then
	printf 'updated %s; keymap block already present\n' "$bin_dir/agt-session-position"
	exit 0
fi

{
	printf '\n%s\n' "$marker"
	position=1
	while [ "$position" -le 9 ]; do
		printf 'command "Session %s" cmd+%s "$HOME/bin/agt-session-position" %s\n' \
			"$position" "$position" "$position"
		position=$((position + 1))
	done
} >>"$keymap"

printf 'installed %s and added Cmd+1...9 to %s\n' "$bin_dir/agt-session-position" "$keymap"
