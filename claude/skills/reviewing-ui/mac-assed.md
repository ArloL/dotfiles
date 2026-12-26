# Mac-assed target

A Mac-assed Mac app is designed unapologetically for the Mac. It adopts the system's conventions and integrates with its features, so what people know from other Mac apps works here too. It may look distinctive and exist on other platforms. It may not make people relearn menus, windows, keys, selection, text editing or undo.

The term is Collin Donnell's, the definition follows [Brent Simmons](https://inessential.com/2020/03/19/proxyman.html) and [Paulo Andrade](https://pfandrade.me/blog/mac-assed-swiftui-app/); the checks and the verdict rule are ours.

## Core checks

First name the app's main task and its main list, in a sentence. The main task is what the app is for, such as writing in a notes app; finding and sorting are not part of it. Then give each check one result: **pass**, **slip**, **miss**, **n/a** (the app has nothing it applies to) or **not tested**. ◆ is a gate.

- Judge what the app does. Reading a menu shows that a shortcut is listed; pressing it shows that it works.
- The worst part decides. Several slips within one check are one slip.
- Where the table names no slip, a slip is one isolated place that fails, and a miss is anything worse.
- Tried only some parts? Score what you saw and name the rest in that line. *Not tested* means that nothing was tried.

| # | Do | Pass | Slip | Miss |
|---|---|---|---|---|
| C1 ◆ Menu bar | Look in the menus for every toolbar, button and context-menu command, with and without a selection | Standard menus in order, every command listed, unavailable ones dimmed | A command missing, or nothing ever dimmed | Commands of the main task missing |
| C2 Shortcuts | ⌘N ⌘O ⌘S ⌘W ⌘P ⌘F ⌘A ⌘C ⌘V ⌘M ⌘H ⌘Q, where they apply | Each does the usual thing | | |
| C3 Settings | Press ⌘, and move what opens | A separate, movable window, also in the app menu | | An overlay, tab or text file |
| C4 ◆ Own windows | Open two items side by side; n/a for a one-purpose utility | An item opens in its own window | | One window only |
| C5 Window behaviour | Resize, quit and reopen, click another app; change display if there are two | Smooth; comes back; controls and selection fade when inactive | One of these fails | More fail |
| C6 ◆ Keyboard | Arrows in the main list; Page Up, Page Down, Home, End; Return and Esc in dialogs; ↑/↓ from a search field | All work | The main task works by keyboard, something else doesn't | The main task needs the mouse |
| C7 Selection | Shift-click and Command-click, then act on the selection | Ranges and scattered items both work | One of the two | Neither |
| C8 Context menus | Select one row, Control-click another | Relevant menu, target outlined, selection unchanged | Target not outlined, or selection changes | No menu where one is expected |
| C9 ◆ Undo | Undo and redo typing and formatting; then delete, move and rename an item and undo that | All reverse and return | Typing does, but an action on an item doesn't | Undoing what was typed or drawn fails, or takes too much |
| C10 Text | In a text field ⌥→ ⇧⌥→ ⌃A ⌃E ⌃K, a text replacement ("omw "), a misspelling, ⌃⌘D; the Services menu | As in TextEdit; a code editor may leave replacements off | Some missing, or its own key system | Most missing |
| C11 Drag and drop | File in from the Finder, reorder, content out | Every direction that makes sense here works, with feedback | One fails | All fail |
| C12 The user's Mac | Dark mode, title-bar double-click, login items | Follows the system without being told; asks before running in the background | Follows only after a setting | Can't follow, or installs helpers silently |

Before C5, read *Close windows when quitting an application*: it is on by default, and an app that then opens without its windows hasn't failed. *Keyboard navigation* and *Full Keyboard Access* change C6. Change settings only on a test account or a virtual machine. `mac-vm.md` has one ready.

Published verdicts on an app go stale: test the version in front of you. Wait a second after each input before reading the result.

## Bonus

Name those present; they change no result. Scriptable or in Shortcuts, Quick Look and Spotlight, a thorough manual, customisable toolbar or shortcuts, a title-bar document icon, type to select, one Undo for a bulk action.

## Verdict

The first row that fits:

| Verdict | When |
|---|---|
| **Misses the target** | a gate is a miss, or two core checks are |
| **Near** | one miss, or more than two slips |
| **Not established** | a check was not tested, or a gate only in part |
| **Meets the target** | anything else |

For *Near*, say which untested parts could still turn it into a miss.

## Where a failed check goes

| Case | Goes to |
|---|---|
| Breaks Apple's current guide | fix list, as a defect, rated |
| Guide silent or optional, but it hurts a task | fix list, guide "none", rated |
| Neither | target table only, not rated |
| Deliberate, as the app's docs say | *Your decisions*, not rated |

Every failed check, wherever it goes, keeps its result in the target table and counts in the verdict.

## Report section

After *WCAG only*: the verdict and the row that decided it; one line per core check with its result, what was seen and a link to its finding; the bonus traits present. Toolkit, custom or stock looks, icon shapes, launch time and memory appear nowhere in it.
