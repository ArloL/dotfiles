# macOS privacy and security review

Permissions outlive the apps they were given to, so go through this every few
months, after trying out software, and on each new Mac. Last checked against
macOS 27.2.1, with the names its English System Settings uses.

## Collect

The terminal needs Full Disk Access for the first command. `2` means allowed,
`0` denied.

```zsh
sqlite3 -readonly "/Library/Application Support/com.apple.TCC/TCC.db" \
  "select service, client, auth_value, date(last_modified, 'unixepoch')
   from access order by service, client"

csrutil status; spctl --status; fdesetup status
/usr/libexec/ApplicationFirewall/socketfilterfw --getglobalstate
sysadminctl -screenLock status
sysadminctl -smbGuestAccess status
softwareupdate --list
sharing -l
netstat -an -p tcp | grep LISTEN
launchctl list | grep -v com.apple
ls -l ~/Library/LaunchAgents /Library/Launch{Agents,Daemons}
sfltool dumpbtm
```

## Permissions

System Settings hides permissions of uninstalled apps; the database query shows
them. Microphone, Camera, Automation and Files & Folders are in a second
database that macOS 27 doesn't let a terminal read, so check those in System
Settings → Privacy & Security.

For every entry: is the app still installed, when was it last used, and which
feature needs this? The date often shows what it was turned on for.

- [ ] Full Disk Access: terminals and editors pass it on to everything they run,
      including Claude, extensions and build scripts
- [ ] Device Control and Data Access (Accessibility before macOS 27, still
      `kTCCServiceAccessibility` in the query): allows controlling any app,
      reading and sending email, monitoring the keyboard and recording the
      screen. Turn it on for a test run, then off again
- [ ] Screen & System Audio Recording: only apps you share your screen from
- [ ] Input Monitoring and Remote Desktop: usually empty
- [ ] Automation: watch for System Events, Finder and terminals as targets
- [ ] Files & Folders: editors rarely need Desktop, Documents or iCloud Drive
- [ ] Microphone and Camera, then the sites allowed in the browser
- [ ] Location Services, Contacts, Calendars, Reminders, Photos, Media & Apple
      Music, Speech Recognition, Bluetooth, Local Network

Before turning something off, search `~/Developer` for what uses it. Tests that
skip when access is missing stay green.

## Choices

Anything allowed that isn't listed here needs a reason or gets turned off.

| App | Allowed | Why |
|---|---|---|
| Albert | Full Disk Access | `apple_notes` plugin |
| Firefox | Screen & System Audio Recording, Microphone, Camera | Slack calls in the browser |
| Ghostty, VS Code | Full Disk Access | scripts and Claude, including the query above |
| Handy | Device Control and Data Access, Microphone | dictation into other apps |
| Slack | Screen & System Audio Recording, Microphone, Camera | fallback for calls |
| Teams | Screen & System Audio Recording, Microphone, Camera | calls |
| Terminal | Full Disk Access | fallback for Ghostty |
| VS Code | Automation of Music | `music-stuff` tests, which skip without it |

Ghostty and VS Code get Device Control and Data Access, and VS Code Screen &
System Audio Recording, only while Breezy's replay and platform tests run. VS
Code gets Camera only for Breezy's `phone-record.swift`, which records an iPhone
over USB. IntelliJ needs no Files & Folders access. File Sharing stays on where
it is used.

## System

- [ ] FileVault, System Integrity Protection and Gatekeeper on
- [ ] Firewall on
- [ ] Screen locks immediately, guest account off
- [ ] macOS up to date
- [ ] General → Sharing → File Sharing: off, or limited to one account with its
      Full Disk Access option off. Admins can otherwise reach more than the
      listed folders
- [ ] General → Sharing: Remote Login and Screen Sharing off unless used
- [ ] General → Login Items & Extensions, and launch agents: each one known, and
      the files it points to still exist

## Uninstalled apps

`tccutil` rejects the ID of an app that is gone. An empty app with the same ID
gets around that. Always pass an ID: without one, `tccutil` resets every app.

```zsh
forget() {
  local service="$1" id="$2" dir app
  local lsregister=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
  [[ -n "$service" && -n "$id" ]] || { echo "usage: forget SERVICE ID"; return 1; }
  dir="$(mktemp -d ~/Applications/forget.XXXXXX)" || return 1
  app="$dir/stub.app"
  mkdir -p "$app/Contents/MacOS"
  plutil -create xml1 "$app/Contents/Info.plist"
  plutil -insert CFBundleIdentifier -string "$id" "$app/Contents/Info.plist"
  plutil -insert CFBundleExecutable -string stub "$app/Contents/Info.plist"
  plutil -insert CFBundlePackageType -string APPL "$app/Contents/Info.plist"
  printf '#!/bin/sh\n' > "$app/Contents/MacOS/stub"
  chmod +x "$app/Contents/MacOS/stub"
  "$lsregister" -f "$app"
  sleep 1
  tccutil reset "$service" "$id"
  "$lsregister" -u "$app"
  rm -rf "$dir"
}

forget SystemPolicyAllFiles com.example.app
```

The service is the name from the query without `kTCCService`. `All` as the
service also clears the permissions the query can't show.

- [ ] Leftover files: `find ~/Library -maxdepth 4 -iname '*NAME*'`
- [ ] Leftover updater: `launchctl bootout gui/$(id -u)/LABEL`
