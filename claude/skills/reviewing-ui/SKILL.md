---
name: reviewing-ui
description: Use when asked to review, critique or audit the UI, UX or usability of an app, site or command-line tool, to say what to fix in it before a release, or to check it against platform conventions, a HIG, Material, WCAG or other UI style guides.
---

# Reviewing a UI

You built up knowledge of the app while finding its screens, so you can no longer tell what is obvious. Fresh agents say what a newcomer understands, what the guides hold against your notes, and which findings don't survive.

**Guides:** `~/Developer/ui-style-guides`; read its `README.md` and `catalog.md` first. If its `text/` is missing, stop and say so: it isn't in git, so it has to be copied from another Mac. Never cite a guide from memory.

**Mac-assed:** when the user asks whether a Mac app is Mac-assed, Mac-like or a good Mac citizen, read `mac-assed.md`: run its checks in step 4, and add its section to the report.

Leave the app's code alone. Commit, push or open issues only when asked. Keep working files outside the app's repository.

## Steps

1. **Pin and list.** Note the commit. Read the app's spec, decisions and known gaps. List every surface in `surfaces.md`: screens, dialogs, empty, error, offline and busy states, on each platform its users have.
2. **Photograph** each surface in the running app, with invented data; the app's own end-to-end tests are the quickest way in. Look at every picture: does it show what its name says? A surface you can't reach gets a reason. Before noting a failure, rule out your own setup: base path, missing backend, a development build without its service worker.
3. **Newcomers.** Photograph the main tasks step by step, first start included. Give them to two fresh agents (`briefs/newcomer.md`), never forks; two per platform only where the screens differ. This runs beside step 4.
4. **Use and measure it.** Leave half-filled forms, enter wrong and long input, go back, go offline. Measure target sizes, contrast, focus and text at 200 %. Number everything you notice in `notes.md`, without guides.
5. **Look up.** Add to the notes where newcomers went wrong or guessed, and drop those nobody would act on: this is the most expensive step. Fresh agents search the guides for and against each note (`briefs/lookup.md`), one agent per 15 notes or so. Exactly one of them also looks for what you missed.
6. **Write and rate findings,** merging notes with one cause.
7. **Challenge.** Fresh agents try to refute every finding (`briefs/challenger.md`), up to 15 each. Check their evidence, then correct, drop or keep, and multiply again.
8. **Report.**

## What decides

| Case | Decided by |
|---|---|
| Defect on a platform | that platform's current guide: Apple's; Android's, then Material's |
| Platform guide silent, or a web page | WCAG and ARIA |
| Passes the platform's guide, fails WCAG | no defect: a line under *WCAG only* |
| Historic guides, other design systems | support a principle, never decide |
| Departs from a guide on purpose, as the app's docs say | no defect: goes under *Your decisions*, with what it costs and the evidence |
| No guide, but it hurts a task | a finding, with guide "none" |

**Ratings.** Rate each finding three times, as in the perfection game: 1, 1.1, 1.2, 1.4, 1.6, 2, 2.5, 3, 5 or 10, where 1 means that nothing is to be gained and 10 that it couldn't be more.

| | 10 | 5 | 2.5 | 1.6 | 1.1 |
|---|---|---|---|---|---|
| **Likely:** how often those it affects run into it | daily | weekly | monthly | once, as at setup | hardly ever |
| **Bad:** how much better that moment would be without it | loses data, or work that is long to redo | can't finish, or is misled unnoticed | wrong turn, wait or a little retyping | hesitates | looks |
| **Easy:** the fix, with its tests and what it could break | a line | one place | several places | a new part | a redesign |

Rate for the app's users as its docs describe them; where they don't, some use large text or a screen reader. A trouble only some have is rated for them. Seeing the screen isn't yet running into the trouble. Split a finding whose troubles need separate fixes. Multiply the three with a script; the product is the rank, highest first, and on a tie the worse one goes first. How a finding is known stays beside it in words, and what newcomers only predicted is checked before anyone fixes it. A fix that changes what the owner decided keeps its rank and is marked *yours to say*; deliberate departures from a guide aren't rated.

## Report

Short enough to read in one go; details only where they change what to do.

1. Commit, platforms, verdict in two sentences, and the findings to fix first.
2. **Fix list**, by rank. First a table: finding, the three ratings, product, *yours to say*. Then each has: where, with picture; what a person meets; guide, year, page or source file, and any guide that disagrees; how it is known (seen, measured, code, or *n of m newcomers*); fix; a few words on any rating that surprises.
3. **WCAG only**, if there is any.
4. **Your decisions:** what the evidence says about each deliberate departure.
5. **Works well; keep it.**
6. **Try with a person:** at most eight questions the review couldn't settle.
7. **Coverage:** every surface, grouped, with where it was seen or why not. Newcomers were agents looking at stills: call what they said predictions.
8. **Challenged:** how many findings stood, were corrected and fell, and each fallen one with its reason.

If the report is public, quote at most a sentence of a guide and copy no figures.
