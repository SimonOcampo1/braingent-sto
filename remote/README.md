# braingent remote MCP

`search` and `read` over your memories and vault notes, for Claude on claude.ai, the phone and cloud agents. Sessions stay local (`braingent mcp`).

Deploy this folder as its own Vercel project (`npx vercel link`, then `npx vercel deploy --prod`). If the project is connected to the Git repo, set its Root Directory to `remote`: otherwise every push deploys the repo root, which has no `api/`, and the server answers 404. With Root Directory set, a push deploys it, and a manual deploy runs from the repo root. Variables:

| Variable | What |
|---|---|
| `BRAINGENT_REPO` | your private knowledge repo, `owner/name` |
| `GITHUB_TOKEN` | fine-grained token: that one repo, Contents read-only |
| `BRAINGENT_KEY` | what you type once when connecting |
| `BRAINGENT_SECRET` | signs the OAuth tokens; changing it disconnects every client |

Then in claude.ai: Settings → Connectors → Add custom connector → `https://<project>.vercel.app/mcp`.
A cold start reads the repo in about 13 s; a warm function reuses it for 5 minutes.
