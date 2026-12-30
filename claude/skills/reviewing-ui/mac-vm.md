# A macOS VM to drive Mac apps in

Runs without a window, away from the owner's screen, keyboard and data. Each review starts from a fresh clone of the image in `~/.tart`; needs `tart` from `Brewfile.work`. `scripts/mac-vm/vm`:

| | Does |
|---|---|
| `start` | clones the image if there is no VM, and runs it; blocks, so start it in the background |
| `setup` | once per clone, about a minute: the driver, macOS's two permission prompts, *Keyboard navigation* on, *Close windows when quitting* off |
| `batch <file.zsh> <bundle id> [columns]` | runs a file in the guest and joins its pictures into one sheet; 75 s at most, `T=` changes that |
| `run <seconds> '<command>'` | one command in the guest |
| `stop`, `delete` | delete it after the review; the image stays |

Files reach the guest through `~/.cache/mac-vm/share`, `$S` there, read-only. It loses symbolic links: pass an app as a tar and unpack it in the guest. Pictures land in `~/.cache/mac-vm/shots`.

In a batch, coordinates are points on a screen of 1600 × 1000:

- `D windows`, `D menus` (dimmed items marked, shortcuts), `D tree <depth>` (controls with frames, `SEL`, `FOCUS`)
- `K <key code> [csot]` (⌘⇧⌥⌃), `D type <text>`, `C <x> <y> [csot]`, `D double|right|move <x> <y>`, `D scroll <x> <y> <dy> <dx>`, `D drag <x> <y> <x> <y>`
- `D slow <x> <y> <x> <y> <csot or ""> <name>`: a drag with a picture just before the drop, in `/tmp/<name>.png`; name it `s-…` to have it in the sheet
- `P <name> [x,y,w,h]`: a picture
- `A` for `D` drives whatever is in front, such as a drag that starts in the Finder. `D` refuses unless its app is

Traps:

- `K` and `C` wait a second; after anything else wait 1 to 1.5 s before reading.
- Coordinates move with windows, so read them from `D tree` rather than from an older picture.
- Try a surprise in TextEdit too, before it counts as the app's fault.
- A drag from the Finder may move the file: put it back before the next try.
- AppleScript to anything but System Events waits for a permission prompt: photograph the screen when a command hangs.
- Settings written with `defaults` reach an app at its next start. Full Keyboard Access can't be switched on that way.
- `sdef` needs Xcode, which the guest lacks; run it on the host.
