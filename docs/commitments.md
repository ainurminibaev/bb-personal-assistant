# Commitments between people and the daily digest

People promise each other things in group chats. The platform keeps them in one list and tells the owner once a day
what appeared, what was closed and what is late — without a model call per message and without writing to the chats.

- **Command** `vallis-commitments` (`deploy/vallis-commitments`, tools.yml line `commitments`): reads a day of a group
  from the bridge's conversation archive, keeps the list, renders the digest. `--help` lists the commands,
  `guide` prints the procedure of the daily run.
- **Skill** `commitments` (`.bb/skills/commitments`): how the owner turns a group on, asks about the list and corrects
  it in words. It comes only to the owner's conversation.
- **Daily run**: one scheduled turn in a subthread of the owner's conversation — `collect`, the agent writes down
  new commitments and closes those the chat closed in words, `render`, the digest goes to the owner.

## What is kept

One record per commitment: number, chat, who, for whom, what, due, kind (promise, accepted request, agreement),
whether it is certain, state (open, done, cancelled; an agreement is only noted), the link to the message, the task
in the tracker if there is one, the next step, and the history of changes with who said it and where.
The text of the chat is not copied: only the wording of the commitment and the link.

One folder per installation: `<installation>/local/commitments` — in the folder of the coordinator project of the
plugin settings, else in the plugin's own data folder (`<BB data>/plugins/personal-assistant/`), the same rule as
for case cards. Files: `config.json` (chats, time zone, language, recipients), `ledger.json`, `journal.jsonl`,
`transcripts/<date>/<chat>.txt`, `digests/<date>.md`.

## Who does the work

The agent's turn may be sandboxed (Codex writes only inside its own folders), and every conversation must see one
list. So `vallis-commitments` run in a conversation keeps nothing itself: it hands its arguments to the plugin
(`bb personal-assistant commitments …`), and the plugin starts the same program on the server's side with
- the installation's folder (no setting or variable of the agent moves it), and
- the thread BB names for the call — the bridge then decides what that conversation may read and where it may send,
  whatever the agent's own environment says.

`--help` and `guide` answer on the spot.

## Boundaries

- Only groups named by the owner; a private chat cannot be added.
- The archive is read through `bb telegram-projects search-history`, so the bridge decides what the calling
  conversation may see; the command works from the owner's conversation and its subthreads.
- A group's or a person's conversation runs only `vallis-commitments mine` (guest thread guard; skill
  `my-commitments`): `--chat` shows the open commitments of that chat, `--person` — the person's own, from the chats
  they take part in, and lets them close their own. The command asks the bridge whether the calling conversation
  may read that chat or is that person's private chat; the rest of the list and its folder stay closed.
- Other recipients besides the owner (`recipients add`): `render --for <ID>` takes only the chats that person
  writes in — the bridge's own measure of membership.
- The digest goes to the owner. A group gets a digest only when the owner turned it on for that group
  (`chats add <chat> --post on`), and only of itself, without mentions. The digest of several chats never goes to
  a chat or to another person. Writing to people about their commitments is a later stage.
- The text is short: the day in two or three lines, then only overdue (🔴) and due today or tomorrow (🟡), at most
  10 items, and «ещё N открытых — в PDF». `post` always attaches the PDF of the full list (by people and dates, with
  numbers, dates and links; closed, changed and agreed today); `render --pdf` (or `set --pdf on`) makes it on
  request. Where `vallis-pdf` is missing or fails, the answer says so and the whole list goes as text.
- Numbers people see are short and every chat has its own (1, 2, 3… in the order of the digest, kept per chat in
  `config.json` → `numbers`); a closed item gives its number back. «3 сделано» is resolved by the last digest or list
  of the chat where it was said (`--in owner|<group>|<person>`); `#12` is the record itself.
- A day with nothing new, closed, changed, overdue or due is not sent (`"send": false`).
- Sending is one step with composing: `post --owner | --chat <chat> | --for <ID>` takes the address from the same
  argument as the content, so a chat's digest cannot go to another chat by the agent's mistake. `render` only
  composes, to look at.

## Check

`python3 -m unittest tests.test_commitments` — an invented chat: a promise with a due date gets into the list, the
day is read in one request (three for 450 messages), «вопрос снят» closes, «решили иначе» changes and keeps what was,
a missed day is picked up, two chats stay apart, a private chat is refused.
