# Claude Code's commands go on after a glob without a match, as in bash; scripts behave as ever
if [[ -n ${CLAUDECODE-} && -n ${ZSH_EXECUTION_STRING-} ]]; then unsetopt nomatch; fi
