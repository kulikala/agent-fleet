# Languages

English (`en`) and Japanese (`ja`) are shipped. Each language is a pack of messages: keys starting with `ui.` (page), `msg.` (records and tool messages) and `cli.` (command output).

## Which language is shown

A run has its own language:

- the language set by the latest `run.set` request (the page owner sends it from the Settings tab, or an agent with `op <run-id> run.set language=<code>`), unless that request cleared it (the requests in `references/requests.md` of the `dispatch-tasks` skill)
- without such a request, `language` in the job definition, which `start --language <code>` overrides

When the run sets none, or the machine that builds the page has no pack for it, the page opens in that machine's `language` setting, else in `en`.

A viewer can choose another language in the page's Settings tab. The choice is kept in their browser and applies whatever language the run sets; "Language of the run" goes back to it.

Command output uses the machine's `language` setting, then `en`. A text missing in a language appears in English.

Texts that instruct an agent (the updater's brief, worker prompts, notices to a session, stop reports) are English in every language, and are not part of a pack to translate.

The page gets every pack registered on the machine that builds it, so register a pack on the machine that runs the updater. A `run.set` request is accepted only on a machine that has the pack. The page picks up a new pack at its next update.

## Pack format

A user pack is `<config folder>/lang/<code>.json`, a JSON object with:

| Key | Content |
|---|---|
| `meta.code` | The language code, the same as the file name |
| `meta.name` | The language's own name |
| `messages` | Message key to text |

Placeholders are `{name}`. `{app}` stands for the tool's name, which is the text of `ui.app.name`. A key `<key>.one` is used instead of `<key>` when the argument `count` is 1; add it only where the language needs a singular form. A pack for a shipped code (`en`, `ja`) may contain only the texts it changes; a pack for any other language needs every key, where keys already registered for that language count.

## Add a language

1. `agent-fleet lang init <code> -o <file>` writes a pack with every English text to translate.
2. Translate the values and set `meta.name`. Keep the keys, the placeholders, and the command and option names inside texts.
3. Fix and repeat `agent-fleet lang check <file>` until there are no errors.
4. `agent-fleet lang add <file>` checks again and registers it. Texts of a pack already registered for the language stay unless the file gives them anew.

A full pack has well over a thousand texts. When agents translate it, divide the keys among sub-agents and give all of them one glossary of the recurring terms (task, worker, run and so on), so that the same thing keeps one name. A new language is added only as one file with every key, so merge their parts before `check`.

## Keep a pack up to date

An update of the tool adds message keys. `lang list` shows the registered languages and the keys each lacks. `agent-fleet lang init <code> --missing -o <file>` writes only those keys for a registered user pack; translate them, then `lang check` and `lang add` merge them into the pack.
## Packs of a plugin folder

`<plugin folder>/lang/<code>.json` has the same form, and gives a plugin's own texts to labels of items, tabs, blocks and openers. A later pack wins: shipped, plugin folders in their order, then the pack added with `lang add`.

- A plugin's own keys start with `x.<plugin name>.`, the name being the one in `plugin.yaml` or, without it, of the registration. Define each in `en`, which the other languages fall back to.
- A pack for a language that is neither shipped nor registered must also hold every text of the tool.
- A pack may replace the texts of `en` and `ja`, page texts included, except those that instruct an agent.
- A pack that replaces `ui.app.name` changes what the tool is called on pages and in messages. A page takes the name from the packs of the machine that runs its updater, and command output from those of the machine that runs the command, so register the packs on each of these machines. Replace the text in both `en` and `ja`; other languages use the `en` text unless their own pack has the key. The command itself stays `agent-fleet`.

Check: `agent-fleet lang check --plugin <folder>` reports no errors.

## What is not translated

Text written by people or engines is shown as written: job titles and descriptions, task values, progress steps, notes, request and reply texts, engine output, error text from the operating system, names and paths.
