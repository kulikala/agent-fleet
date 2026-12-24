# The progress page

## Publishing the page

Publish the file that `snapshot` writes, not the template inside the skill.

1. Run `agent-fleet snapshot <run-id>` and publish the `index.html` it names as an artifact, following the guide of Claude's artifact tools. Note the slug.
2. Declare the page's capabilities: pass the content of `scripts/agent_fleet/page-capabilities.json` (database rules, assets, user, comments) to the tool that declares capabilities. That tool takes `base_version`, the version id the publish returned, and creates a new version; keep the new version id.
3. Get the owner's user id with the database `whoami` tool, then run `agent-fleet page set --slug <slug> --owner <id> --add <run-id>`.
4. Run `agent-fleet snapshot --slug <slug>` and publish again under the same slug, giving the version id from step 2 as `base_version`, so that the page knows its slug.

Afterwards, add or remove runs with `page set --add` or `--remove`, then `page poke`; the page needs no republishing. When capabilities change, declare them before republishing.

The page wakes the driving session with a comment, which only the owner's page sends. When that fails, or the page is opened as a file, it shows a text with the requests in it for the user to paste to the agent.
## The updater without background sub-agents or comments

Where sub-agents run only in the foreground, the updater blocks the conversation until it stops. Either start it after the user agrees to wait, or, while no updater runs, follow the brief yourself until `page next` returns `stop` or the user is done with the page.

A request sent after the updater stopped with `no_change` waits in the page's database until a comment from the page wakes this session. Where you cannot watch comments, run `page poke` when the user says they sent something, or at your next check on the run.
