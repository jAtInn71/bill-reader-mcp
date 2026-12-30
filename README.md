# Bill Reader

Turns photos and PDFs of bills into searchable spending data. Upload bills on a web page, check what the AI read, and ask Claude questions about them through MCP.

> "How much did I spend on groceries last month?" · "Which bills are due this week?"

## How it works

```
photo or PDF ──> Claude reads it ──> arithmetic checks ──> person reviews ──> SQLite
                                                                               │
                                       web page + Excel export <───────────────┼──> MCP tools for Claude
```

| File | Job |
|---|---|
| `billreader/models.py` | The shape of a bill, shared by every other part |
| `billreader/extract.py` | Sends the image or PDF to Claude and gets structured data back |
| `billreader/checks.py` | Plain-code checks: do the numbers add up, are the dates sensible |
| `billreader/db.py` | Storage, search, totals, duplicates |
| `billreader/mcp_server.py` | The MCP tools |
| `billreader/web.py`, `static/index.html` | Web app |
| `evals/run_eval.py` | Accuracy test |

### Design choices

- **AI output is not trusted.** Ordinary code checks the totals, the dates and the GSTIN check digit, and each bill stays "not reviewed" until a person saves it.
- **A failed check triggers a second look.** The AI reads the bill again, the better reading is kept, and values that changed are marked for a person to check.
- **The same bill is not counted twice.** MCP refuses a repeat unless told it is a separate purchase.
- **Totals say what they leave out**, such as bills with no date, not reviewed or possibly repeated.
- **Money is stored as whole paise/cents**, so sums have no rounding errors. Different currencies are never added together.
- **Totals are calculated in SQL, not by the AI.**
- **MCP has no delete tool**, and can only read files from one inbox folder.

## Run it

Needs Python 3.12.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python scripts/make_samples.py --demo
.venv/bin/python -m uvicorn billreader.web:app --port 8010
```

Open http://localhost:8010. The second-last command adds 12 made-up bills; skip `--demo` to start empty.

### Turn on automatic reading

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

To use a key, copy `.env.example` to `.env` and add it there. Reading is paid by usage, and `MAX_AI_READS_PER_DAY` limits it. Without a key, uploads still work and you type in the details. Bill files are sent to the Claude API for reading; the default model, Claude Opus 5.6, needs 30-day data retention.

## Connect Claude (MCP)

For Claude Code, from this folder:

```bash
claude mcp add bill-reader -e PYTHONPATH="$PWD" -- "$PWD/.venv/bin/python" -m billreader.mcp_server
```

| Tool | Job |
|---|---|
| `add_bill` | Save a bill read from an image in the chat |
| `update_bill` | Correct only the fields that are wrong |
| `search_bills`, `get_bill` | Find bills, see one in full |
| `spending_summary` | Totals by category, shop or month |
| `item_spending` | Total for one product, such as milk |
| `upcoming_dues`, `mark_bill_paid` | What to pay, and what was paid |
| `list_inbox`, `read_bill_file` | Read files from `data/inbox` (local only) |

You can also share a bill image in the chat and ask Claude to save it. That uses `add_bill` and needs no API key. `read_bill_file` does need one.

## Tests and accuracy

```bash
.venv/bin/python -m pytest
.venv/bin/python scripts/make_samples.py
.venv/bin/python evals/run_eval.py --limit 5
```

The accuracy test makes one paid AI call per bill, or two when the checks fail. Results: **not measured yet**. Run it, then put your numbers here.

The samples are computer-made (clean, tilted and poor quality) and easier than real bills. For a result you can quote, put 30 to 50 real bills with correct answers in `evals/real` and run with `--folder evals/real`. That folder is never committed.

## Put it online

The `Dockerfile` works on any host that runs containers. You need:

1. A **persistent disk mounted at `/data`** and writable by the app, or all bills are lost on restart
2. These secrets in the host's settings: `ANTHROPIC_API_KEY`, `APP_PASSWORD` (10+ characters)
3. HTTPS, which most hosts provide
4. One running copy only, because SQLite is a single file

For MCP access online, also set `MCP_TOKEN` (24+ characters) and connect with:

```bash
claude mcp add --transport http bill-reader https://YOUR-SITE/mcp --header "Authorization: Bearer YOUR_TOKEN"
```

## Current limits

- One shared password and one shared set of bills; no separate user accounts
- No HEIC photos; use JPG, PNG, WEBP or PDF
- Online MCP uses a token, so apps that need OAuth sign-in cannot connect yet
