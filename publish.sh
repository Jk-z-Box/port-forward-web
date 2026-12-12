#!/usr/bin/env bash
# Run from a trusted machine already signed into the GitHub CLI.
set -euo pipefail
cd -- "$(dirname -- "$0")"
v=$(<VERSION)
owner=$(gh api user --jq .login)
repo="$owner/port-forward-web"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
stage="$tmp/port-forward-web"
mkdir "$stage"
files=(VERSION README.md deploy.py index.html login.html web_auth.py pfw-install.sh pfw-menu.sh portforwarder.py relay.py state.py uninstall.sh publish.sh tests)
for f in "${files[@]}"; do cp -R "$f" "$stage/"; done
find "$stage" -name __pycache__ -type d -prune -exec rm -rf {} +
export COPYFILE_DISABLE=1
(cd "$stage" && python3 -B -m unittest discover -s tests -v)
tar -C "$tmp" -czf "$tmp/port-forward-web-v$v.tar.gz" port-forward-web
git -C "$stage" init -b main
git -C "$stage" add -- .
git -C "$stage" commit -m "Release v$v"
gh repo create "$repo" --public --source "$stage" --remote origin --push
git -C "$stage" tag "v$v"
git -C "$stage" push origin "v$v"
gh release create "v$v" "$tmp/port-forward-web-v$v.tar.gz" --repo "$repo" --verify-tag --title "v$v" --notes "Version $v"
digest=$(shasum -a 256 "$tmp/port-forward-web-v$v.tar.gz" | awk '{print $1}')
printf 'd=$(mktemp -d) && cd "$d" && curl -fLsS https://github.com/%s/releases/download/v%s/port-forward-web-v%s.tar.gz -o pfw.tgz && echo "%s  pfw.tgz" | sha256sum -c - && tar -xzf pfw.tgz && sudo bash port-forward-web/pfw-install.sh\n' "$repo" "$v" "$v" "$digest"
