#!/bin/sh
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
script="$here/select-session-by-number.sh"
installer="$here/install.sh"
tmp=$(mktemp -d "${TMPDIR:-/tmp}/session-position-smoke.XXXXXX")
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
fake="$tmp/agtermctl"
log="$tmp/select.log"

fail() {
	printf 'FAIL: %s\n' "$1" >&2
	exit 1
}

cat >"$fake" <<'EOF'
#!/bin/sh
case ${1:-} in
	tree) printf '%s\n' "$FAKE_TREE" ;;
	session) printf '%s\n' "$*" >>"$FAKE_LOG" ;;
	keymap) printf '{"result":{"keymap":{"path":"%s"}}}\n' "$FAKE_KEYMAP" ;;
	*) exit 64 ;;
esac
EOF
chmod +x "$fake"

run_position() {
	position=$1
	tree=$2
	: >"$log"
	FAKE_TREE=$tree FAKE_LOG=$log AGTERMCTL=$fake AGT_WINDOW_ID=win AGT_SOCKET=/tmp/test.sock \
		"$script" "$position"
}

tree='{"result":{"tree":{"sidebarVisible":false,"sidebarMode":"tree","workspaceFilter":false,"workspaces":[{"collapsed":true,"sessions":[{"id":"a"},{"id":"b"}]},{"sessions":[{"id":"c"}]}]}}}'
run_position 3 "$tree"
grep -qx 'session select --target c --window win --socket /tmp/test.sock' "$log" || \
	fail "tree order, collapse independence, or addressing"

tree='{"result":{"tree":{"sidebarMode":"tree","workspaceFilter":true,"workspaces":[{"sessions":[{"id":"a"}]},{"focused":true,"sessions":[{"id":"b"},{"id":"c"}]}]}}}'
run_position 2 "$tree"
grep -qx 'session select --target c --window win --socket /tmp/test.sock' "$log" || \
	fail "workspace focus order"

tree='{"result":{"tree":{"sidebarMode":"flagged","workspaceFilter":true,"workspaces":[{"focused":true,"sessions":[{"id":"a","flagged":true},{"id":"b"}]},{"sessions":[{"id":"c","flagged":true}]}]}}}'
run_position 2 "$tree"
grep -qx 'session select --target c --window win --socket /tmp/test.sock' "$log" || \
	fail "flagged order"

run_position 9 "$tree"
test ! -s "$log" || fail "out-of-range position selected a session"

set +e
"$script" 0 >/dev/null 2>&1
rc=$?
set -e
test "$rc" -eq 2 || fail "zero position did not return usage exit 2"

test_home="$tmp/home"
keymap="$tmp/custom config/keymap.conf"
mkdir -p "$(dirname "$keymap")"
printf 'map cmd+x = copy\n\n# session-position-shortcuts\ncommand "Session 1" cmd+1 "$HOME/bin/agt-session-position" 1\nmap cmd+y = paste\n' >"$keymap"
HOME=$test_home AGTERMCTL=$fake FAKE_KEYMAP=$keymap "$installer"
HOME=$test_home AGTERMCTL=$fake FAKE_KEYMAP=$keymap "$installer"
installed="$test_home/bin/agt-session-position"
test -x "$installed" || fail "runtime script was not installed"
test ! -e "$test_home/.config/agterm/keymap.conf" || fail "installer ignored the active keymap path"
grep -qx 'map cmd+x = copy' "$keymap" || fail "installer lost content before its block"
grep -qx 'map cmd+y = paste' "$keymap" || fail "installer lost content after a partial block"
test "$(grep -c '^# session-position-shortcuts$' "$keymap")" -eq 1 || fail "installer duplicated its block"
test "$(grep -c '^# /session-position-shortcuts$' "$keymap")" -eq 1 || fail "installer omitted its end marker"
test "$(grep -c '^command \"Session [1-9]\" cmd+[1-9] ' "$keymap")" -eq 9 || fail "installer did not add nine chords"
grep -Fq 'agterm 0.22.0 or later' "$here/README.md" || fail "README advertises an unsupported agterm version"

printf 'session-position-shortcuts smoke: ok\n'
