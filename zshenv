# Environment variables
export XDG_CONFIG_HOME="$HOME/.config"

# Move zsh config to $XDG_CONFIG_HOME
export ZDOTDIR="$XDG_CONFIG_HOME/zsh"

# Login shells load config from .zprofile instead, because the system zprofile
# runs after this file and may reorder or reset PATH
[[ -o login ]] || . "$ZDOTDIR/config"

# With ZDOTDIR inherited, zsh skips this file and loads that one itself
. "$ZDOTDIR/.zshenv"
