# T3 Inbox

**One number in your bar: the [T3 Code](https://t3.codes) threads waiting on you**, the same count as T3's own sidebar inbox (not settled, not snoozed, not working), across this machine and your other T3 machines. The T3 mark turns your theme's accent color while an active thread is newly done and unread, and pulses while a thread waits on your input or approval.

No sign-in, no pairing, no setup: install it and the count is there. One click for the list, one click to jump into the thread. It stays small on purpose, a glance rather than a dashboard.

![T3 Inbox panel: 7 threads waiting across a laptop and a server, with running and snoozed counts](preview.png)

![The bar widget: T3 mark and count](docs/bar.png)

_Screenshots use the built-in demo data (`demo` setting)._

- **Bar:** T3 mark + count of waiting threads. The mark turns the theme's accent color while an active thread is newly done and unread, and pulses while an active thread waits on your input or approval. Snoozed and settled threads never light it up. Hover: waiting · unread · needs input · snoozed · working.
- **Click:** a panel with awaiting-input, unread, working and snoozed counts, then the threads per machine, attention first (needs input, then unread done, then working, then waiting; `?` needs input, `✓` unread, `●` working, `󰐃` pinned; the `?`, `✓`, and `●` markers use the accent color). A row opens that thread in the T3 Code desktop app (`t3code://threads/<environment>/<thread>`). `s` or the footer shows snoozed threads with their wake time.
- **Right click** (or Enter in the panel): focus the T3 Code window, or launch it.
- **Middle click** (or `r`): refresh now. Otherwise it refreshes every 30 s and on each open.

Unofficial; not affiliated with T3 Tools or Omarchy.

## Install

```sh
omarchy plugin add https://github.com/raphaelpra/omarchy-t3-inbox --enable
```

Remote machines (optional), as `label=ssh-target`, space-separated:

```sh
omarchy bar set prasquier.t3-inbox remotes "server=me@server"
```

Each remote needs key-based ssh (`BatchMode=yes`, no prompt) and `sqlite3` on its side.

## Remove

```sh
omarchy plugin remove prasquier.t3-inbox
```

It writes nothing anywhere, so there is nothing else to clean.

The T3 mark comes from T3 Code's own repository (MIT); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Settings

| Key | Default | |
|---|---|---|
| `remotes` | `""` | `label=ssh-target` pairs, space-separated |
| `interval` | `30` | refresh interval, seconds (min 5) |
| `windowClass` | `com.t3tools.T3Code` | window focused on right click |
| `desktopId` | `com.t3tools.T3Code` | desktop entry launched when no window exists |
| `demo` | `false` | made-up threads instead of T3's data, to try it out |

## How it reads T3

`t3-inbox-status` (Python 3, stdlib only) opens `$T3CODE_HOME/userdata/statev2.sqlite` (default `~/.t3`) read-only and lists top-level threads whose `settledOverride` is not `settled`; subagent threads and threads delegated from another thread stay out, as in T3's sidebar. For each thread it mirrors T3 0.1.17's presented run and unread check (the latest non-silent run completed after `lastVisitedAt`, excluding quiet scheduled-task output) and flags pending runtime requests as needing input; snoozed threads count as neither. Counts are computed in SQLite over all of them; the list itself is capped at 500 rows with fields cut to size inside the query, and a remote answer is read against a 1 MiB budget. Remotes run the same query with `sqlite3 -readonly -json` over ssh. It never writes T3's state. Tested with T3 Code 0.1.17; T3's database may change in any update.

Dependencies: `python3`, `ssh` and remote `sqlite3` for remotes, `gio`, `gtk-launch`, `omarchy-launch-or-focus` (all ship with Omarchy).

## License

MIT
