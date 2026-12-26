# In a new guest: settings, the driver, and the two permissions macOS asks for
mkdir -p ~/t; cd ~/t; swiftc -O "$S/drive.swift" -o drive || exit
defaults write -g AppleKeyboardUIMode -int 3
defaults write -g NSQuitAlwaysKeepsWindows -bool true
pkill -x Terminal; osascript -e 'tell application "System Events" to get name of first process' >/tmp/asked 2>&1 &
screencapture -x /tmp/asked.png & sleep 2
for i in {1..8}; do
  f=($(./drive com.apple.UserNotificationCenter tree 9 2>/dev/null | grep 'AXButton Allow' | grep -oE '[0-9]+' | head -4))
  (( $#f == 4 )) && ./drive any click $((f[1]+f[3]/2)) $((f[2]+f[4]/2)); sleep 1
done
# a notice about the guest agent stays until clicked, over the top right of every window
./drive any click 1400 90; sleep 2; pkill -x 'System Settings'
./drive perms; echo "System Events: $(</tmp/asked)"
