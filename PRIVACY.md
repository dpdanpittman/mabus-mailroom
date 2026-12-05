# Privacy policy

Mabus Mailroom is a program you run on your own computer. It lets an AI agent that you
run (an MCP client such as Claude Code or Claude Desktop) read, and only if you opt in,
draft or send mail in Gmail accounts that you connect. For the accounts where you also
allow it, it can read your Google Calendar (and change it too, if you allowed calendar
writes) and work with Google Drive files: only files this app created or that you opened
with it.

## There is no service

- Mabus Mailroom has no server. The author runs no service for it and receives no data
  from it.
- It does not collect, upload, store remotely, sell or share any of your data.
- It contains no analytics, telemetry, tracking or advertising.

## Who it talks to

- Mabus Mailroom itself connects only to Google: the Gmail API
  (`gmail.googleapis.com`), the Google Calendar API (`www.googleapis.com/calendar/v3`,
  only for accounts where you allowed calendar access), the Google Drive API
  (`www.googleapis.com/drive/v3`, only for accounts where you allowed Drive access) and
  Google's OAuth endpoints (`accounts.google.com`, `oauth2.googleapis.com`).
- It uses your own Google Cloud OAuth client. The project ships no client ID.
- During sign-in, Google redirects your browser to a one-time listener on
  `127.0.0.1` on your own machine.
- If you choose a password manager as the token store, Mabus Mailroom runs that password
  manager's command-line tool on your machine. That tool works under its own privacy
  terms.

## What it asks Google for (OAuth scopes)

Each account grants only the scopes you choose when you add it:

- `https://www.googleapis.com/auth/gmail.readonly`: always. Search and read mail,
  labels and attachments.
- `https://www.googleapis.com/auth/gmail.compose`: only for an account you add in
  drafts or send mode. Save drafts and send mail. Read-only accounts never ask for it.
- `https://www.googleapis.com/auth/calendar.readonly`: only for an account you add with
  `--calendar`. Read your calendars and events. It cannot create, change or delete
  anything in a calendar.
- `https://www.googleapis.com/auth/calendar.events`: only for an account you add with
  `--calendar-write`. Create, change and delete events on your calendars, and email the
  people invited when you ask Google to send updates
  ([Calendar scopes](https://developers.google.com/workspace/calendar/api/guides/scopes)).
- `https://www.googleapis.com/auth/drive.file`: only for an account you add with
  `--drive`. See and manage the files this app itself created and the files you opened
  with it; it never sees the rest of your Drive
  ([Drive scopes](https://developers.google.com/drive/api/guides/about-auth)).

## Google Calendar (optional)

- Calendar access is off unless you add an account with `--calendar` or
  `--calendar-write`. For any other account, Mabus Mailroom never calls the Calendar API.
- Reads make two calls and no others: the list of your calendars (`calendarList.list`)
  and the events in one calendar between two times (`events.list`).
- With `--calendar-write`, the program can also create, change and delete events
  (`events.insert`, `events.patch`, `events.delete`) and set your own reply on an
  invitation, for that account only. It edits a recurring event as the whole series,
  and it never touches calendar settings or sharing.
- From the calendar list it passes on, per calendar: its id, name, whether it is your
  primary calendar, your access role and its time zone.
- From the events (at most 62 days and at most 250 events per request) it passes on,
  per event: its id, title, start and end, whether it is all-day, location, the first 600
  characters of the description, status, the organizer's email address, the number of
  attendees (not their names or addresses) and whether it shows you as busy or free.
  Cancelled events are left out.
- Calendar data is not stored. It is read on request, held in memory only while the
  answer is built, and handed only to the MCP client you run, the same as email.

## Google Drive (optional, drive.file only)

- Drive access is off unless you add an account with `--drive`. For any other account,
  Mabus Mailroom never calls the Drive API.
- The `drive.file` scope limits what it can touch: files this app created and files you
  opened with it. It cannot see or change the rest of your Drive.
- It can list and read those files (text content, and Google Docs as a plain-text
  export; at most 2 MiB), create and update text files, copy them, move them to trash
  (never delete permanently), and share them with one person or a link. Emptying the
  trash stays with you.
- Drive content (file names, text, everything) is untrusted data, wrapped between the
  same markers as email, and is not stored.

## What is stored, and where

- Your OAuth tokens and your OAuth client are kept in the store you choose: your
  operating system's keychain, a file encrypted with AES-256-GCM under your passphrase,
  or your password manager. They are never written in plain text. A service copy, if you
  run one, reads them from systemd credentials that you sealed yourself; a write service
  copy additionally needs `export-credential --write-service`, which refuses every write
  grant unless that flag is given.
- A small settings file (account aliases, email addresses, modes, granted scopes, and
  password-manager settings) is kept on your machine in `~/.config/mabus-mailroom` (or `%APPDATA%\mabus-mailroom`,
  or `MABUS_MAILROOM_HOME`), readable only by your user.
- Email, calendar and Drive content is processed on your machine and handed only to the
  MCP client you run.
  Attachments are read as text in memory and never saved to disk. What your MCP client
  or AI provider does with that content is covered by their own terms.

## Google API Services User Data Policy

Mabus Mailroom's use of information received from Google APIs follows the
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements. In plain words:

- Data from Google APIs is used only to provide the features you use: searching and
  reading your mail, saving drafts or sending mail in the accounts where you turned
  that on, reading your calendar in the accounts where you allowed that, and working
  with the Drive files described above.
- It is not transferred to anyone, except to the MCP client you run, at your request.
- It is not used for advertising, and it is not sold.
- No human reads it. The author never has access to it.

## How to revoke access

- Run `mabus-mailroom remove <alias>`. This revokes the grant at Google, including
  calendar or Drive access if you gave it, and deletes the stored tokens for that account. (If two aliases point to the same address, it deletes
  the tokens but does not revoke, so the other alias keeps working.)
- At any time, you can also remove access in your Google Account: Security >
  Third-party apps and services (https://myaccount.google.com/connections), then
  remove your OAuth client.

## Changes

Changes to this policy are made in this file, and its history is in the repository.
The same text is published at https://mabus.ai/mabus-mailroom/privacy.

## Contact

Questions about this policy or about Mabus Mailroom: open an issue at
https://github.com/dpdanpittman/mabus-mailroom/issues.

Last updated 2026-12-04.
