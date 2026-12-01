#!/usr/bin/env bash
# TD-5427: a forced EGL failure must never leave a blank window.
#
# Usage: egl-fallback-smoke.sh <the packaged app: .AppImage, AppRun or tst-desk>
#
# Needs xvfb-run, dbus-run-session, xdotool and Mesa's EGL vendor file
# (Ubuntu: xvfb xauth dbus xdotool libegl-mesa0). SHOTS=<dir> also saves a
# screenshot of each case (needs ImageMagick's `import`). Each case runs on its
# own virtual display with an empty home folder and a private session bus, so
# no real data folder or keychain is touched. package.yml runs it on the
# x86_64 and aarch64 AppImages.
#
# Both failures are real ones, forced from the environment:
#   recovers  Mesa asked for OpenGL ES 1.0. The web view stays up and draws
#             nothing until compositing is off.
#   gives-up  an EGL vendor file naming a library that does not exist. The web
#             process aborts with "Could not create default EGL display" and no
#             setting helps: a dialog, then exit 1.
#   preset    the same, with WEBKIT_DISABLE_COMPOSITING_MODE already set: no
#             relaunch.

set -euo pipefail

if [[ -z "${EGL_SMOKE_INSIDE:-}" ]]; then
  APP=${1:?usage: egl-fallback-smoke.sh <app executable>}
  APP=$(cd "$(dirname "$APP")" && pwd)/$(basename "$APP")
  CASES=${CASES:-"recovers gives-up preset"}
  for case in $CASES; do
    EGL_SMOKE_INSIDE=$case xvfb-run -a -s "-screen 0 1280x860x24" "$0" "$APP"
  done
  echo "egl fallback smoke passed: $CASES"
  exit 0
fi

APP=$1
CASE=$EGL_SMOKE_INSIDE
MESA=/usr/share/glvnd/egl_vendor.d/50_mesa.json
SANDBOX=$(mktemp -d)
mkdir -m 700 "$SANDBOX/run"
LOG="$SANDBOX/.local/share/tst-desk/logs/host.log"
OUT="$SANDBOX/app.out"
echo '{"file_format_version":"1.0.0","ICD":{"library_path":"libEGL_tst_missing.so.0"}}' \
  >"$SANDBOX/missing-vendor.json"

case "$CASE" in
  recovers)
    test -f "$MESA" || { echo "no Mesa EGL vendor file at $MESA" >&2; exit 1; }
    # A shorter wait than the shipped 20 s, still far above a healthy paint.
    VARS=("__EGL_VENDOR_LIBRARY_FILENAMES=$MESA" MESA_GLES_VERSION_OVERRIDE=1.0
      TST_DESK_PAINT_TIMEOUT_SECS=10) ;;
  gives-up)
    VARS=("__EGL_VENDOR_LIBRARY_FILENAMES=$SANDBOX/missing-vendor.json") ;;
  preset)
    VARS=("__EGL_VENDOR_LIBRARY_FILENAMES=$SANDBOX/missing-vendor.json"
      WEBKIT_DISABLE_COMPOSITING_MODE=1) ;;
  *) echo "unknown case $CASE" >&2; exit 1 ;;
esac

env -i HOME="$SANDBOX" PATH=/usr/bin:/bin LANG=C.UTF-8 XDG_RUNTIME_DIR="$SANDBOX/run" \
  DISPLAY="$DISPLAY" XAUTHORITY="${XAUTHORITY:-}" APPIMAGE_EXTRACT_AND_RUN=1 "${VARS[@]}" \
  setsid dbus-run-session -- "$APP" >"$OUT" 2>&1 &
PID=$!

finish() {
  kill -- "-$PID" 2>/dev/null || true
  rm -rf "$SANDBOX" 2>/dev/null || true
}
trap finish EXIT

fail() {
  echo "::error::egl fallback ($CASE): $1"
  echo "--- host.log"; cat "$LOG" 2>/dev/null || true
  echo "--- app output"; tail -40 "$OUT" || true
  exit 1
}

# wait_for <what> <command...>: up to 90 s.
wait_for() {
  local what=$1
  shift
  for _ in $(seq 1 900); do
    "$@" >/dev/null 2>&1 && return 0
    kill -0 "$PID" 2>/dev/null || fail "the app ended while waiting for $what"
    sleep 0.1
  done
  fail "no $what after 90 s"
}

shot() {
  [[ -n "${SHOTS:-}" ]] || return 0
  mkdir -p "$SHOTS" && import -window root "$SHOTS/egl-$CASE.png"
}

count() { grep -c -- "$1" "$LOG" 2>/dev/null || true; }

if [[ "$CASE" == recovers ]]; then
  wait_for "relaunch" grep -q "relaunching once with WEBKIT_DISABLE_COMPOSITING_MODE=1" "$LOG"
  wait_for "painted window after the relaunch" \
    grep -q "main window painted.*relaunched without compositing" "$LOG"
  sleep 3 # for the screenshot: let the first view settle
  shot
  [[ $(count "relaunching once") == 1 ]] || fail "relaunched more than once"
  [[ $(count "giving up") == 0 ]] || fail "gave up after painting"
else
  TITLE="TST Desk cannot draw its window"
  wait_for "error dialog" xdotool search --name "$TITLE"
  sleep 1
  shot
  grep -q "Could not create default EGL display" "$OUT" || fail "EGL did not fail as forced"
  grep -q "Log line: the web view did not draw" "$OUT" || fail "the dialog names no log line"
  grep -q "Web process: Could not create default EGL display" "$OUT" ||
    fail "the dialog does not quote the web process"
  [[ $(count "giving up") == 1 ]] || fail "no single give-up line in host.log"
  RELAUNCHES=1
  [[ "$CASE" == preset ]] && RELAUNCHES=0
  [[ $(count "relaunching once") == "$RELAUNCHES" ]] ||
    fail "expected $RELAUNCHES relaunch(es)"
  [[ $(count "main window painted") == 0 ]] || fail "a window that cannot draw claimed to paint"
  # Close the dialog as a person would (Enter on its button).
  xdotool windowfocus --sync "$(xdotool search --name "$TITLE" | head -1)" key Return
  for _ in $(seq 1 300); do
    kill -0 "$PID" 2>/dev/null || break
    sleep 0.1
  done
  kill -0 "$PID" 2>/dev/null && fail "still running 30 s after the dialog was closed"
  STATUS=0
  wait "$PID" || STATUS=$?
  [[ "$STATUS" == 1 ]] || fail "exit status $STATUS, expected 1"
fi

echo "--- egl fallback ($CASE) passed"
grep -E "host started|web view|relaunch|main window painted|giving up|stop shortcut" "$LOG" || true
