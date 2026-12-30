#!/usr/bin/env bash
# Run without arguments for isolated deployment tests, or pass a server tarball.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
src="$tmp/source"
dst="$tmp/install"
license=dbha-cli.THIRD_PARTY_LICENSES
export CLI_TEST_LOG="$tmp/services"

fail() {
    echo "CLI deployment test failed at line: $1" >&2
    exit 1
}
trap 'fail "$LINENO"' ERR

if (( $# )); then
    tar -tzf "$1" > "$tmp/files"
    for file in bin/dbha-cli "bin/$license" etc/cli.yaml; do
        grep -Fxq "dbha-v2-server/$file" "$tmp/files"
    done
    if grep -q '/toolkits/dbha-cli' "$tmp/files"; then
        fail "$LINENO"
    fi
    tar -xOzf "$1" "dbha-v2-server/bin/$license" | cmp - "$root/docs/licenses/dbha-cli.THIRD_PARTY_LICENSES"
    tar -xOzf "$1" dbha-v2-server/etc/cli.yaml | cmp - "$root/etc/cli.yaml"
    echo "CLI server archive: OK"
fi

deploy() {
    bash "$root/scripts/deploy.sh" -y -r server -m "$1" -s "$src" -t "$dst" > "$tmp/deploy.log" 2>&1
}

mkdir -p "$src"/{bin,toolkits,etc/templates,lib}
cp "$root"/etc/templates/{admin,analysis,receiver}.yaml "$src/etc/templates/"
cp "$root"/etc/{dbha-v2.server.rc.example,cli.yaml} "$src/etc/"
cp "$root/scripts/lib/guard-utils.sh" "$src/lib/"
touch "$src"/toolkits/dbha-{cluster,bwmgr}
for name in admin analysis receiver cli; do
    printf '%s\n' '#!/bin/sh' 'echo "${0##*/} $1" >> "$CLI_TEST_LOG"' > "$src/bin/dbha-$name"
done
if deploy install; then fail "$LINENO"; fi
grep -Fq "bin/$license" "$tmp/deploy.log"
echo first > "$src/bin/$license"
chmod 0755 "$src/bin/$license"
deploy install
[[ -x "$dst/bin/dbha-cli" && ! -e "$dst/toolkits/dbha-cli" ]]
[[ "$(stat -c %a "$dst/etc/cli.yaml")" == 600 ]]
[[ "$(stat -c %a "$dst/bin/$license")" == 644 ]]

touch "$dst"/etc/{admin,analysis,receiver}.yaml
echo 'custom: true' > "$dst/etc/cli.yaml"
echo '# updated' >> "$src/bin/dbha-cli"
echo second > "$src/bin/$license"
deploy update
cmp "$src/bin/dbha-cli" "$dst/bin/dbha-cli"
cmp "$src/bin/$license" "$dst/bin/$license"
[[ "$(stat -c %a "$dst/bin/$license")" == 644 ]]
[[ "$(cat "$dst/etc/cli.yaml")" == 'custom: true' ]]
grep -Fxq 'dbha-admin stop' "$CLI_TEST_LOG"
grep -Fxq 'dbha-admin daemon-start' "$CLI_TEST_LOG"
if grep -q 'dbha-cli' "$CLI_TEST_LOG"; then fail "$LINENO"; fi

rm "$dst/etc/cli.yaml"
deploy update
[[ ! -e "$dst/etc/cli.yaml" ]]
dst="$tmp/no-config"
rm "$src/etc/cli.yaml"
deploy install
deploy update
[[ -x "$dst/bin/dbha-cli" && ! -e "$dst/etc/cli.yaml" ]]
rm "$src/bin/$license"
if deploy update; then fail "$LINENO"; fi
grep -Fq "bin/$license" "$tmp/deploy.log"
echo "CLI deployment: OK"
