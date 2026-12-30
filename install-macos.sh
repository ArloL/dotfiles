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
    local dotfiles=("bashrc" "bash_profile" "config" "default-gems" "zshenv" "puppet-lint.rc" "mavenrc" "gradle")

    # setup symlinks in homedir
    createSymlinks "${scriptPath}" "${HOME}" "${backupDir}" 1 dotfiles[@]
}

setupBin() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    # backup directory
    local backupDir="${HOME}/dotfiles_backup/bin"

    # list of files/folders to symlink in homedir
    local binfiles=("update-everything" "base64-encode-stdin.sh" "yarn-link"  "git-push-main" "get-audio" "get-video" "overcast-upload" "ghostty" "resource-lease" "lease" "claude-account" "free-run")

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

    # cclogged by a fixed path: a mise shim can refuse to run in a project with an untrusted mise.toml
    mkdir -p "${HOME}/.local/bin"
    ln -sfn \
        "${HOME}/.local/share/mise/installs/github-arlo-l-cclogged/latest/cclogged" \
        "${HOME}/.local/bin/cclogged"
}

setupAlbert() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    local preferencesDir="${HOME}/Library/Preferences/albert"
    local themesParentDir="${HOME}/Library/Application Support/albert/widgetsboxmodel"

    # backup directory
    local backupDir="${HOME}/dotfiles_backup/albert"

    # the files/folders to symlink
    local albertConfig=("config")
    local albertThemes=("themes")

    mkdir -p "${preferencesDir}" "${themesParentDir}"

    # setup symlinks for albert
    createSymlinks "${scriptPath}/config/albert" "${preferencesDir}" "${backupDir}" 0 albertConfig[@]
    createSymlinks "${scriptPath}/config/albert" "${themesParentDir}" "${backupDir}" 0 albertThemes[@]

    # the plugins are submodules
    local pluginsDir="${HOME}/Library/Application Support/albert/python/plugins"
    local albertPlugins=("apple_notes")

    git -C "${scriptPath}" submodule update --init
    mkdir -p "${pluginsDir}"
    createSymlinks "${scriptPath}/config/albert/plugins" "${pluginsDir}" "${backupDir}" 0 albertPlugins[@]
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

# which Mac this is decides between Brewfile.private and Brewfile.work
setupHomebrew() {
    local scriptPath
    scriptPath=$( cd "$( dirname "$0" )" && pwd )

    local machineFile="${scriptPath}/config/homebrew/machine"
    local machine=""

    if [ -s "${machineFile}" ]; then
        return
    fi

    until [ "${machine}" = "private" ] || [ "${machine}" = "work" ]; do
        read -r -p "Is this Mac private or work? " machine \
            || fail "Write private or work to ${machineFile}"
    done
    echo "${machine}" > "${machineFile}"
}

setupHome
setupHomebrew
setupBin
setupVSCode
setupSdkman
setupEclipse
setupClaude
setupAlbert
setupServices
setupMusicIcon
setupHandoff
