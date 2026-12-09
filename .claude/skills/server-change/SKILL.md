---
name: server-change
description: Draft a change that adds or alters something on the production server (a systemd unit or timer, a package, a sudoers rule, a script in a home directory, a journald or other /etc setting, a GitHub secret the deploy workflow reads) - the steps for Heikki to run with a check and an undo for each, the private runbook updated through its real path in the same session, the restart safe list and deploy workflow looked at, and every server detail kept out of what goes on GitHub. Use when a task needs anything on the server beyond what a deploy does, when Heikki types /server-change, or asks to draft server steps or update the runbook.
---

# A change on the server

Claude has no access to the server: it drafts, Heikki runs, and the runbook (`DEPLOY.md`) records
what is there. A server change that lands without its runbook entry is lost the next time the
server has to be rebuilt, since that file is the only record of the setup. The runbook is private
and everything else is public. Nothing here pushes; the repository side of the change still goes
through `/pre-push`.

## 1. Is it a server change at all?

It is, if after the push something on the server differs from what a deploy (checkout, venv install
from the lock, restart) produces: a unit or timer, a package, a sudoers drop-in, a group membership,
a script outside the checkout (`nightcheck.sh` and its patterns too), a file under `/etc`, a cron
entry, a GitHub secret or variable. A change only to code the server already runs from the checkout
(a tool a timer starts, say) is a normal deploy, and this skill does not apply.

Read the runbook first: `DEPLOY.md`'s "What runs on the production server now" table, and the
section of anything the change touches. Draft against what is there, using its names and paths.

## 2. Draft the steps for Heikki

Put them in the runbook (step 3), in the section of the thing they change, so Heikki copies them
from there. Each step:

- **One copy-paste block.** A whole file goes in as `sudo tee <path> > /dev/null <<'EOF'` ... `EOF`
  (quoted `EOF`, so nothing expands), and the step says to copy from `sudo tee` to `EOF`.
- **A dry run first** where the thing has one (`--dry-run` of a tool, `systemd-analyze verify` of a
  unit, `visudo -cf` of a sudoers file), before anything is enabled.
- **Run as the right user.** The bot user's home is private, so a command in the checkout runs as
  `sudo -u <bot user> bash -c 'cd <checkout> && ...'`, not as Heikki's own login.
- **A check with the expected output**: `systemctl status`, `systemctl list-timers`, `sudo -l -U
  <user>`, `id <user>`, `stat -c '%a %U' <file>`, a `--version`. Say what a good result looks like,
  so Heikki can tell without asking.
- **An undo**: how to take it back (`disable --now` and remove the files, then `daemon-reload`;
  `rm` the drop-in), so a change that misbehaves on a game night comes out in one step.

Specific kinds:
- **sudoers**: a drop-in under `/etc/sudoers.d/`, mode 0440, checked with `visudo -cf` *before* it is
  moved into place (a broken file there locks out sudo). Allow exact commands with their arguments,
  never a wildcard or a shell.
- **systemd**: say whether the timer is `enable --now`, when its first run will be, and where it
  logs. A oneshot that outlives the probes it starts needs `TimeoutStartSec=infinity`.
- **A GitHub secret**: Heikki sets it (`gh secret set NAME` reads the value from stdin; the value
  never appears in the chat or a file). The workflow reads it as `secrets.NAME`, never `vars.`:
  variables are printed unmasked in public deploy logs.
- **A package**: from the distribution, or the source the runbook already uses; note that
  `unattended-upgrades` will update it and may restart the bot with it.

## 3. Update the runbook in the same session

`DEPLOY.md` in the checkout is a symlink to the real file in iCloud Drive, and the edit tools refuse
to write through it. Edit the target:

    readlink DEPLOY.md        # the path to edit

Update, as the change needs:
- **"What runs on the production server now"**: a row for a new thing, or the changed row.
- **The thing's own section**: what it is for, the install steps (step 2), the checks, the undo.
  Until Heikki confirms it is in place, its heading says `(drafted <date>, not done yet)`, like the
  Q account's; afterwards `(installed <date>)`.
- **"How the current server got here (history)"**: a dated line once it is done, with what was
  removed or kept as a backup.
- **"Setting up a new server from scratch"**: the step a rebuild would need, if it is a lasting
  part of the setup.

Then check the symlink survived:

    ls -l DEPLOY.md           # must still show ->

A plain file there means iCloud no longer gets the changes: say so at once.

## 4. The repository side

- **`.github/needs-restart.sh`**: a new file under `src/`, or any path not on the safe list,
  restarts the bot on deploy. Add a path to the safe list only if the bot never reads it (a script
  only a timer runs is in `tools/`, which is already safe), and add a case to
  `tests/test_deploy_needs_restart.py`. A wrong entry there means a change the bot runs deploys
  without the restart it needs.
- **`.github/workflows/ci-cd.yml`**: a new secret, sudo command or deploy step goes in the same
  change as the runbook's matching step. A deploy step that runs before Heikki has made the server
  change fails the deploy: say which has to happen first.
- **`tools/README.md`**, if a tool now runs on the server by itself.
- **Order**: usually push first (pulled without a restart if only safe paths changed), then
  Heikki installs. Say which order this change needs and why.

## 5. Nothing from the server on GitHub

The repository is public. The commit message, the issue, the skill text and every tracked file
say "the server", "the bot's user", "the service", "the checkout", never the address, hostname,
logins, paths, the service's name or anything from the runbook. Runbook paths stay in the runbook.

    .venv/bin/python tools/issue_check.py scan <draft files>

checks a draft comment or commit message (it reads the real values from the ignored
`tools/fetch_night.conf`); `/pre-push` scans the outgoing diff again.

## 6. When Heikki reports it done

- Change the section's heading to `(installed <date>)`, add the history line, check the symlink.
- If it needs a first-run check (a timer's first run, a pattern's first night), note what to look
  for in the issue's `## Status` through `/issue-update`, and in a project memory if it is a
  follow-up outside the repository.
- Post on the issue what was installed and how it was checked, in the words of step 5.
