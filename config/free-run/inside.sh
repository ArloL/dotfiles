# Runs in the container. stdin: a CI log or nothing. stdout: a tar of `events` and `patch`. Exit code 3: can't be fetched.
exec 3>&1 1>&2
out=$(mktemp -d)
cat > /tmp/ci.log
[ -s /tmp/ci.log ] || rm -f /tmp/ci.log

git init --quiet work && cd work || exit 1
export GIT_TERMINAL_PROMPT=0
git fetch --quiet --depth 1 "https://github.com/$REPO" "$REF" || exit 3
git checkout --quiet FETCH_HEAD || exit 1
start=$(git rev-parse HEAD)

timeout 200 mise install || timeout 400 mise install || echo "free-run: not all of the repository's tools could be installed"
eval "$(mise env --shell bash)"
timeout --kill-after=10 "$SECONDS_LIMIT" \
  opencode run --standalone --format json --model "opencode/$MODEL" "$JOB" < /dev/null > "$out/events"
code=$?

git add --all && git diff --cached --binary "$start" > "$out/patch" || exit 1
tar --directory "$out" --create --file - events patch >&3
exit "$((code == 124 || code == 137 ? 124 : code ? 4 : 0))"
