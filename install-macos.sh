#!/usr/bin/env bash
############################
# Install the dotfiles on macOS systems.
############################

set -o errexit
set -o nounset

fail() {
    echo "${1}"
    exit 1
}

createSymlinks() {
    local sourceDirectory=${1}
    local targetDirectory=${2}
    local backupDirectory=${3}
    local withDot=${4}
    declare -a symlinks=("${!5}")

    if [ ! -d "${sourceDirectory}" ]; then
        fail "Directory ${sourceDirectory} does not exist."
    fi

    if [ ! -d "${targetDirectory}" ]; then
        fail "Directory ${targetDirectory} does not exist."
    fi

    for symlink in "${symlinks[@]}"; do

        # "source:name" links source under a different name, "name" uses it as is
        local linkSource="${symlink%%:*}"
        local linkName="${symlink##*:}"

        if [ "${withDot}" -eq "1" ]; then
            local fullLinkTarget="${targetDirectory}/.${linkName}"
        else
            local fullLinkTarget="${targetDirectory}/${linkName}"
        fi

        # continue if already a symlink
        if [ -h "${fullLinkTarget}" ]; then
            echo "Skipping ${linkName}, symlink already exists"
            continue;
        fi

        # move any existing files/dirs to $backupDirectory
        if [ -a "${fullLinkTarget}" ]; then

            echo "${backupDirectory}"
            # create backupDirectory if it does not exist
            if [ ! -d "${backupDirectory}" ]; then
                mkdir -p "${backupDirectory}"
            fi

            echo "Moving existing ${linkName} to ${backupDirectory}"
                mv "${fullLinkTarget}" "${backupDirectory}/${linkName}"
        fi

        echo "Creating symlink ${fullLinkTarget}."
        ln -s "${sourceDirectory}/${linkSource}" "${fullLinkTarget}"

    done

    # unset otherwise symlink contains last iteration value
    unset symlink
}

setupHome() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    # backup directory
    local backupDir="${HOME}/dotfiles_backup"

    # list of files/folders to symlink in homedir
    local dotfiles=("bashrc" "bash_profile" "config" "default-gems" "zshenv" "puppet-lint.rc" "mavenrc" "gradle" "zprofile")

    # setup symlinks in homedir
    createSymlinks "${scriptPath}" "${HOME}" "${backupDir}" 1 dotfiles[@]
}

setupBin() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    # backup directory
    local backupDir="${HOME}/dotfiles_backup/bin"

    # list of files/folders to symlink in homedir
    local binfiles=("update-everything" "base64-encode-stdin.sh" "yarn-link"  "git-push-main" "get-audio" "get-video" "overcast-upload" "ghostty")

    mkdir -p "${HOME}/bin"
    chflags hidden "${HOME}/bin"

    # setup symlinks in homedir/bin
    createSymlinks "${scriptPath}/bin" "${HOME}/bin" "${backupDir}" 0 binfiles[@]
}

setupVSCode() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    local vsCodeDir="${HOME}/Library/Application Support/Code"

    # backup directory
    local backupDir="${vsCodeDir}/dotfiles_backup"

    # the folders to symlink for visual studio code
    local vsCodeFolders=("User")

    if [ -d "/Applications/Visual Studio Code.app" ]; then
        mkdir -p "${vsCodeDir}"
        # setup symlinks for visual studio code
        createSymlinks "${scriptPath}/vscode" "${vsCodeDir}" "${backupDir}" 0 vsCodeFolders[@]
    fi
}

setupSdkman() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    local sdkmanDir="${HOME}/.sdkman"

    # backup directory
    local backupDir="${HOME}/dotfiles_backup/sdkman"

    # the folders to symlink
    local sdkmanFolders=("etc")

    if [ -d "${sdkmanDir}" ]; then
        # setup symlinks for sdkman
        createSymlinks "${scriptPath}/sdkman" "${sdkmanDir}" "${backupDir}" 0 sdkmanFolders[@]
    fi
}

setupEclipse() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    local eclipseDir="${HOME}/.eclipse/org.eclipse.oomph.setup/setups"

    # backup directory
    local backupDir="${HOME}/dotfiles_backup/eclipse"

    # the files to symlink
    local eclipseFiles=("user.setup")

    mkdir -p "${eclipseDir}"

    # setup symlinks for eclipse
    createSymlinks "${scriptPath}/eclipse" "${eclipseDir}" "${backupDir}" 0 eclipseFiles[@]
}

setupClaude() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    local claudeDir="${HOME}/.claude"

    # backup directory
    local backupDir="${HOME}/dotfiles_backup/claude"

    # the files/folders to symlink
    local claudeFiles=("settings.json" "AGENTS.md:CLAUDE.md" "skills")

    mkdir -p "${claudeDir}"

    # setup symlinks for claude
    createSymlinks "${scriptPath}/claude" "${claudeDir}" "${backupDir}" 0 claudeFiles[@]
}

# Work account for `claude-work`: own .claude.json and Keychain login, the rest shared with ~/.claude
setupClaudeWork() {
    local workDir="${HOME}/.claude-work"
    local item

    mkdir -p "${workDir}"
    for item in CLAUDE.md settings.json skills rules plugins projects history.jsonl; do
        if [ ! -e "${workDir}/${item}" ] && [ ! -L "${workDir}/${item}" ]; then
            ln -s "${HOME}/.claude/${item}" "${workDir}/${item}"
        fi
    done
}

setupServices() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    # generates the Automator Quick Actions for the apps that are installed
    "${scriptPath}/macos-services/install-services.sh"
}

setupMusicIcon() {
    local mediaDir="${HOME}/Music/Music/Media"
    local dir
    for dir in "${mediaDir}/Automatically Add to Music" "${mediaDir}/Automatically Add to Music.localized"; do
        if [ -d "${dir}" ]; then
            swift - "${HOME}/Music" "${dir}" <<'EOF'
import AppKit
let a = CommandLine.arguments
NSWorkspace.shared.setIcon(NSWorkspace.shared.icon(forFile: a[1]), forFile: a[2], options: [])
EOF
            # type icon, creator MACS, like Finder sets it, so the Dock hides the file
            xattr -wx com.apple.FinderInfo "69636F6E4D414353401000000000000000000000000000000000000000000000" "${dir}/"$'Icon\r'
        fi
    done
}

# hides the other Macs' Handoff apps from the Dock; Universal Control keeps working
setupHandoff() {
    defaults -currentHost write com.apple.coreservices.useractivityd \
        ActivityReceivingAllowed -bool false
}

setupHome
setupBin
setupVSCode
setupSdkman
setupEclipse
setupClaude
setupClaudeWork
setupServices
setupMusicIcon
setupHandoff
