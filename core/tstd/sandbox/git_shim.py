"""The ``git`` that a command of the agent finds first on its ``PATH`` outside (TD-5592).

:func:`tstd.sandbox.git_outside.shim_folder` fills in what stands between two ``@``. All of it
is worked out before the command starts. What the script finds out for itself, where git was
told to work, opens nothing that a program in the closed-off space could have chosen: a folder
is opened only outside the project, or below the parts of ``.git`` that are shut in there.
"""

SHIM = r"""#!/bin/sh
# git for a command that runs outside the closed-off space of TST Desk. It can change the
# project and nothing else on this computer: a program in the space may have put a link where
# git writes. Another project's git is started as it is.
git=@git@ P=@top@ C=@common@
unset CDPATH
# A hook of git's: it is behind the walls already.
[ -z "$TST_DESK_GIT_WALLS" ] || exec "$git" "$@"

quoted() { printf '%s\n' "$1" | sed "s/'/'\\\\''/g; 1s/^/'/; \$s/\$/'/"; }
# One of git's settings, with those that the command line brings.
given=
setting() { eval '"$git"' "$given" config '"$@"' 2>/dev/null; }

# Go where the options before the command say, for good: a folder of the project could be a
# link a moment later. Note the first two words after the command.
n=$# command= skip= words=0 first= second= sign= up=
while [ "$n" -gt 0 ]; do
  a=$1; shift; n=$((n - 1))
  if [ -z "$command" ]; then
    case $a in
      -C|--git-dir|--work-tree|-c|--namespace|--config-env)
        [ "$n" -gt 0 ] || exec "$git" "$a"
        b=$1; shift; n=$((n - 1))
        case $a in
          -C) [ "$b" != - ] || b=./-
              [ -z "$b" ] || cd -P -- "$b" 2>/dev/null || {
                echo "fatal: cannot change to '$b'" >&2; exit 128; } ;;
          --git-dir) export GIT_DIR="$b" ;;
          --work-tree) export GIT_WORK_TREE="$b" ;;
          *) set -- "$@" "$a" "$b"; given="$given $a $(quoted "$b")" ;;
        esac
        continue ;;
      --git-dir=*) export GIT_DIR="${a#*=}"; continue ;;
      --work-tree=*) export GIT_WORK_TREE="${a#*=}"; continue ;;
      --config-env=*) given="$given $(quoted "$a")" ;;
      -*) ;;
      *) command=$a ;;
    esac
  elif [ -n "$skip" ]; then skip=
  else
    case $a in
      -S*|--gpg-sign*) [ "$command" = stash ] || sign=1 ;;
      -s|--sign) [ "$command" != tag ] || sign=1 ;;
      -u|--set-upstream) up=1 ;;
    esac
    case $a in
      @new_valued@) skip=1 ;;
      -*) ;;
      *) words=$((words + 1))
         case $words in 1) first=$a ;; 2) second=$a ;; esac ;;
    esac
  fi
  set -- "$@" "$a"
done
case $command in ''|@no_walls@) exec "$git" "$@" ;; esac

# In the project, or in what lies there.
ours() { case $1/ in "$P"/*) return 0 ;; esac; return 1; }
# A path as it is written, whatever is a link in it.
written() { realpath -ms -- "$1"; }

here=$(pwd -P) kind=$command
case $command in
  clone|init)
    to=.
    case $command$words in clone0|clone1|init0) ;; clone*) to=$second ;; init*) to=$first ;; esac
    ours "$(written "$to")" || [ "$command$to" = init. ] || exec "$git" "$@"
    [ "$command" = clone ] || kind=remote ;;
  @files@|@settings@|@keeps@|worktree|push|fetch) ;;
  *)
    case $(setting --get "alias.$command") in
      '') ;;
      '!'*) kind=pull ;;
      *) kind=$(setting --get "alias.$command"); kind=${kind%% *} ;;
    esac ;;
esac

dir= common= top=
{ read -r dir; read -r common; read -r top; } <<END
$("$git" rev-parse --absolute-git-dir --path-format=absolute --git-common-dir \
    --show-toplevel 2>/dev/null)
END
if [ "$dir" = "$C" ] && ! ours "$C" && ! ours "$here"; then whose=main
elif ours "$here" || ours "$dir" || ours "$top" || [ "$common" = "$C" ]; then whose=own
else
  # Another project's. Its paths are the real ones now.
  [ -z "$dir" ] || [ -z "${GIT_DIR+x}" ] || export GIT_DIR="$dir"
  [ -z "$top" ] || [ -z "${GIT_WORK_TREE+x}" ] || export GIT_WORK_TREE="$top"
  exec "$git" "$@"
fi

keys=1
case $kind in
  @keeps@)
    # It keeps the text of files in the project, so it doesn't see the keys: a link could
    # lead it to one. To sign, it needs them.
    [ -n "$sign" ] || [ "$(setting --type=bool commit.gpgSign)" = true ] ||
      { [ "$kind" = tag ] && [ "$(setting --type=bool tag.gpgSign)" = true ]; } ||
      keys= ;;
esac
if [ -n "$keys" ] && [ -z "${GIT_SSH+x}" ]; then
  # ssh can use a connection that is shared already. It can't open one for others to share, and
  # would give up.
  ssh=${GIT_SSH_COMMAND:-$(setting core.sshCommand)}
  case ${ssh:=ssh} in
    ssh|ssh\ *|*/ssh|*/ssh\ *) export GIT_SSH_COMMAND="$ssh -o ControlMaster=no" ;;
  esac
fi
what=usual
case $kind in
  @files@) what=files ;;
  @settings@) what=settings ;;
  worktree) what=worktree ;;
  push) [ -z "$up" ] || what=settings ;;
esac

set -- -- "$git" "$@"
[ -n "$keys" ] || set -- @no_keys_behind@ "$@"
# A copy that isn't the chat's: its folder, and its own part of the repository.
case $dir in "$C"/worktrees/*)
  set -- --bind "$dir" "$dir" --ro-bind-try "$dir/commondir" "$dir/commondir" \
    --ro-bind-try "$dir/gitdir" "$dir/gitdir" \
    --ro-bind-try "$dir/config.worktree" "$dir/config.worktree" "$@"
  [ -z "$top" ] || ours "$top" || set -- --bind "$top" "$top" "$@" ;;
esac
# A push writes to where it goes, and that may be a repository on this computer.
if [ "$kind" = push ]; then
  while read -r _ to; do
    case $to in file:*) to=${to#file:}; to=${to#//} ;; esac
    [ ! -d "$to/.git" ] || to=$to/.git
    [ -f "$to/HEAD" ] && [ -d "$to/objects" ] || continue
    to=$(cd -P -- "$to" && pwd) || continue
    if ! ours "$to"; then
      set -- --bind "$to" "$to" --ro-bind-try "$to/config" "$to/config" \
        --ro-bind-try "$to/hooks" "$to/hooks" "$@"
    fi
  done <<END
- $first
$(setting --get-regexp '^remote\..*url$')
END
fi
gone=
if [ "$command" = worktree ] && [ "$words" -gt 1 ]; then
  to=$(written "$second")
  if ! ours "$to"; then
    case $first in
      # git takes an empty folder that is there, and only one that is there can be opened.
      add) mkdir -p -- "$to" && to=$(cd -P -- "$to" && pwd) || exit
           set -- --bind "$to" "$to" "$@" ;;
      remove) [ ! -d "$to" ] || { gone=$to; set -- --bind-try "$to" "$to" "$@"; } ;;
    esac
  fi
fi
case $whose-$what in
  own-usual) set -- @own_usual@ "$@" ;;
  own-files) set -- @own_files@ "$@" ;;
  own-settings) set -- @own_settings@ "$@" ;;
  own-worktree) set -- @own_worktree@ "$@" ;;
  main-usual) set -- @main_usual@ "$@" ;;
  main-files) set -- @main_files@ "$@" ;;
  main-settings) set -- @main_settings@ "$@" ;;
  main-worktree) set -- @main_worktree@ "$@" ;;
esac
set -- @caches@ "$@"
if [ -n "$keys" ]; then set -- @keys@ "$@"; else set -- @no_keys@ "$@"; fi
[ -n "$gone" ] || exec "$@"

# git empties the folder of a copy and can't take away the folder itself.
said=$("$@" 2>&1); code=$?
! rmdir -- "$gone" 2>/dev/null || exit 0
[ -z "$said" ] || printf '%s\n' "$said" >&2
exit "$code"
"""
