# Environment variables
export XDG_CONFIG_HOME="$HOME/.config"

# Move zsh config to $XDG_CONFIG_HOME
export ZDOTDIR="$XDG_CONFIG_HOME/zsh"

# Login shells load config from .zprofile instead, because the system zprofile
# runs after this file and may reorder or reset PATH
[[ -o login ]] || . "$ZDOTDIR/config"

# Claude Code's commands go on after a glob without a match, as in bash; scripts behave as ever
if [[ -n $CLAUDECODE && -n $ZSH_EXECUTION_STRING ]]; then unsetopt nomatch; fi
