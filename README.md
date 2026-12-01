# Edinburgh Paper Factory

Turn your research results into a draft paper. You upload your result files, describe your idea in a few sentences and pick a venue. Google's [PaperOrchestra](https://github.com/google-research/paper-orchestra) then writes the paper on the **University of Edinburgh ELM API**. You polish it in a Word-like editor and download the PDF and LaTeX. It runs inside [Herdr](https://herdr.dev).

## For students: install, set up, use

### Before the seminar (once)

Request your own **ELM API key** inside ELM, and note the API base URL shown with it. That's the only thing to prepare: the installer below brings everything else.

### 1. Install (Linux or Mac)

Paste this into a terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/Nando0912/edinburgh-paper-factory/v0.2.0/get.sh | sh
```

On Ubuntu, which ships without `curl`: `wget -qO- https://raw.githubusercontent.com/Nando0912/edinburgh-paper-factory/v0.2.0/get.sh | sh`

It installs only what is missing:

| Step | What | Admin password? |
|---|---|---|
| 1 | git, curl, xz, perl (Linux: your package manager · Mac: Apple's Command Line Tools) | Linux: yes, once |
| 2 | Herdr and the Herdr desktop app (their official installers) | no |
| 3 | This plugin, pinned to the release | no |
| 4 | The plugin's own tools: Python 3.11 (via uv), Node.js 22, LaTeX (TinyTeX), Gentle Shell, PaperOrchestra | no |

**Size and time:** about 1.7 GB on first install (Python packages 1.2 GB, Node.js 200 MB, LaTeX 240 MB), 5-10 minutes. Do it at home, not on the seminar Wi-Fi. Herdr shows no progress during the plugin build: just wait.

**Where things go:** Herdr in `~/.local/bin`; the plugin under `~/.config/herdr/plugins/`; the bundled tools in `~/.local/share/edinburgh-paper-factory/tools/` (kept across plugin updates, so updates are quick). To remove everything, see [Uninstall](#uninstall).

Already have Herdr? `herdr plugin install Nando0912/edinburgh-paper-factory --ref v0.2.0` does steps 3-4.

In the app, **Help > Check my computer** shows what is installed, and can install missing tools.

### 2. Set up

```sh
herdr plugin action invoke edinburgh-paper-factory.open-ui
```

Your browser opens the app at <http://localhost:8501> on **1. Connect ELM**:

1. Paste your ELM API key and base URL, then press **Test connection**.
2. Pick a model from the list and press **Save**.
3. Optional: in **Settings > Connectors**, press **Connect Miro** or **Connect FigureLabs**. Finish the sign-in in the browser that opens (or press **Finish sign-in**). New to Miro or FigureLabs? Each card has a sign-up link.

> Connect on the computer that runs the app: the sign-in returns to `127.0.0.1`.

### 3. Use

| Step | You do | You get |
|---|---|---|
| **2. Upload your results** | Drop your result files (PDF, Word, PowerPoint, Excel, CSV, JSON, notebooks, text), write your idea in a few sentences, press **Build my paper inputs** | An experiment log and an idea summary you can review and edit |
| **3. Choose your venue** | Pick NeurIPS, ICLR, CVPR, ACL, IEEE or Nature, press **Prepare template and guidelines** | The venue's LaTeX template and its formatting rules |
| **4. Generate & download** | Press **Generate my paper** and watch the five stages. **Cancel** stops the run. | **Download PDF** and **Download LaTeX (.zip)** |
| **Edit my paper** | Edit each section like a Word document, then press **Save and update PDF**. **Ask ELM** rewrites a section for you ("make this shorter"). | An updated PDF on the right |

In the editor, citations, equations, figures and tables are locked pills. You can type around them, but you can't break them. Every save keeps a backup in `~/paper-factory/.paper-factory/editor-backups/`.

A new **Generate** asks before it replaces a paper you edited.

The app's **Help** page repeats these steps.

### Uninstall

From the plugin folder (the installer prints it at the end):

```sh
sh bin/paper-factory uninstall          # asks first; keeps your papers and saved keys
sh bin/paper-factory uninstall --all    # also removes your saved keys
```

It stops the app and removes the Herdr layout, the bundled tools, the run state and the plugin. It never deletes your papers (`~/paper-factory`), Herdr, git, or a Gentle Shell, Node.js or uv you already had. Herdr itself: `rm ~/.local/bin/herdr` (and the desktop app from your app launcher).

## What you see in Herdr

| Column | Shows |
|---|---|
| Left (28%) | Launcher: UI status, **Open Upload & Connectors**, **Run pipeline**, **Dry run**, **gentle-shell**. Below it: a file tree of the workspace (`raw_materials/`, `output/`). |
| Center (34%) | Status board: 5 stage cards (Outline, Literature Review, Section Writing, Plotting, Content Refinement) and connector cards (Miro, FigureLabs, Overleaf). Below it: the live terminals, including the PaperOrchestra log and gentle-shell. |
| Right (38%) | Overleaf, Miro and FigureLabs buttons, then a page-by-page preview of the compiled PDF. |

Cards and Herdr's own agent list update live, because the pipeline reports its status to Herdr (OSC 7501):

| State | Card |
|---|---|
| Working | spinner |
| Needs you | missing key or input: fix it in the app (started from a terminal, it waits for Enter) |
| Done | green |
| Error | red, with the reason |

## What the app prepares for PaperOrchestra

| Input | File | Made from |
|---|---|---|
| Idea | `raw_materials/idea_sparse.md` | Your idea text, plus optional keywords, DOIs or reference PDFs (OpenAlex search). ELM writes the gap, hypothesis and contributions. |
| Experimental log | `raw_materials/experimental_log.md` | Your uploads, converted by MarkItDown (tables kept as Markdown). |
| Template | `my_template/template.tex` (+ `.sty/.cls/.bst`) | The venue kit from `venues.json`, or your own `.zip`. |
| Guidelines | `my_template/guidelines.md` | The venue's author guidelines (URL or pasted text), turned into strict rules by ELM. |

## Connectors and keys

Keys are stored in `$(herdr plugin config-dir edinburgh-paper-factory)/.env` (mode `600`), never in this repository.

**Sign-in connectors** (Settings > Connectors). Gentle Shell adds each one as an MCP server and signs in through your browser. The list lives in `connectors.json`; add an entry there to offer another connector.

| Connector | Used for |
|---|---|
| Miro (`https://mcp.miro.com/`) | Draws the methodology flowchart on a Miro board after the run. On Enterprise plans a Miro admin must enable it. |
| FigureLabs (`https://mcp.figurelabs.ai/mcp`) | Draws diagrams and graphical abstracts during Plotting. |

The app never changes or removes a connector you set up yourself under the same name. During a run, ELM may use only that connector's tools.

**Keys** (Settings, some under **Advanced**):

| Key | Needed for |
|---|---|
| `ELM_API_KEY`, `ELM_BASE_URL`, model | Everything (required, step 1) |
| `OPENALEX_API_KEY` | Literature search for the idea. OpenAlex has needed a free key since Feb 2026; without one you get about 100 requests a day. |
| `SEMANTIC_SCHOLAR_API_KEY` | Literature Review (optional, higher rate limits) |
| `MIRO_ACCESS_TOKEN`, `MIRO_BOARD_ID` | Miro without signing in (Advanced) |
| `FIGURELABS_API_KEY` | FigureLabs without signing in (Advanced) |
| `GEMINI_API_KEY` | Optional: diagram images (Gemini image model) and Google Search grounding |
| `OVERLEAF_GIT_URL` | Optional: push the final `.tex` and figures to an Overleaf project. Keep your Overleaf git token in git's credential helper; this app never saves it. |

**Privacy.** Your idea, experiment logs and draft are sent to ELM. Search terms go to OpenAlex and Semantic Scholar. If you connect them, the flowchart goes to Miro and figure prompts go to FigureLabs. Do not upload data your ethics approval does not allow to leave the University.

**Security notes.**
- The UI listens on `127.0.0.1` only and never shows saved secrets back. Leave a field empty to keep its saved value. Use **Remove saved secrets** to delete one.
- If Gentle Shell is not already installed, `install.sh` installs it inside the plugin folder, then runs its first-run setup. That setup also writes outside the plugin folder: `~/.gentle-shell`, `~/.gentle-ai` (Gentle AI settings; telemetry is on by default there) and an `engram` binary in `~/.local/bin`. It applies to your whole user account, so install Gentle Shell yourself first if you want to control this.
- PaperOrchestra's Plotting stage runs Python that the model writes, through `exec`, with your user's permissions. Text from fetched guideline pages, abstracts and your PDFs reaches that model, so only ingest documents you trust. Run the pipeline on a machine or account that holds nothing more sensitive than the paper.

## How this differs from the original brief (and why)

| Brief | Built | Reason |
|---|---|---|
| `plugin.json` | `herdr-plugin.toml` | Herdr's plugin manifest is TOML. `herdr plugin install` reads only that file. |
| Embedded `herdr-web-browser` panes | Buttons that open the system browser, plus a native PDF preview | The Herdr desktop app has no web view; panels are native GPU UI. |
| Layout registered by the plugin | `install.sh` copies the layout and mod into `~/.config/herdr-app` | Plugins (TUI `herdr`) and layouts (desktop `herdr-app`) are separate programs. |
| "Route all LLM calls through ELM" | An adapter (`app/elm_shim.py`) rebinds PaperOrchestra's direct Gemini calls to ELM at run time; any ELM model works | PaperOrchestra calls Google's Gemini client directly in most agents. Two exceptions: literature discovery uses Gemini's Google Search grounding when `GEMINI_API_KEY` is set (otherwise ELM answers and Semantic Scholar verifies the papers), and diagram images need Gemini or FigureLabs. Data plots run on ELM. |
| Raw venue kit as `template.tex` | Step 3 keeps the kit's preamble and writes a PaperOrchestra-style skeleton; the kit's own file is `template_original.tex` | PaperOrchestra's templates are skeletons with marked empty sections; a kit full of instructions would mislead the writer agents. |
| An Overleaf-like visual editor | A built-in section editor in the app, with locked LaTeX pills and a live PDF | Self-hosted Overleaf needs Docker, a database and several GB per laptop; the built-in editor runs in the same app with no extra install. |
| Stage order: … Section Writing → Plotting … | Plotting **runs** before Section Writing; the board still lists your order | Section Writing reads the figure list that Plotting writes, as in PaperOrchestra itself. |

## Use it from another computer (e.g. your MacBook over Tailscale)

The pipeline keeps running on the PC; the MacBook's Herdr desktop shows the same layout, live.

**On the PC (once):**

1. Allow SSH from your tailnet. Either Tailscale SSH: `sudo tailscale set --ssh`, or an SSH server: `sudo apt install openssh-server`.
2. Share the UI with your tailnet only (not the internet):

   ```sh
   sh bin/paper-factory share-ui      # https://<pc>.<tailnet>.ts.net:8443 -> 127.0.0.1:8501
   ```

   Undo it with `sh bin/paper-factory unshare-ui`.

**On the MacBook:**

1. Install the Herdr desktop app, then add the PC under **Settings > Machines** (Add machine lists your `~/.ssh/config` hosts). Use its Tailscale name, e.g. `Host pc` / `HostName <pc>.<tailnet>.ts.net`.
2. Install the layout, replacing `pc` with the name the PC has in Herdr and `<repo>` with this folder's path on the PC:

   ```sh
   ssh pc 'sh <repo>/bin/paper-factory desktop-bundle --machine pc' | tar -xzf - -C ~/.config/herdr-app
   ```

3. In Herdr, press `ctrl-shift-l` until **paper-factory** shows.

**How the remote layout behaves:**

- **Run pipeline**, **Dry run** and **gentle-shell** open terminals on the PC, in a "Paper Factory" space there.
- The board polls the PC every 3 s, and preview pages are copied over as you view them.
- **Open Upload & Connectors** opens the tailnet URL in the Mac's browser.
- Anyone on your tailnet can open that UI. It never shows saved secrets, but it can change settings, so keep the tailnet to your own devices.

## Commands

```sh
sh bin/paper-factory ui [--detach] [--open]     # Streamlit UI on :8501
sh bin/paper-factory run [--dry-run] [--from-stage sections] [--workspace DIR]
sh bin/paper-factory desktop                    # (re)install + switch to the herdr-app layout
sh bin/paper-factory check                      # verify the pinned PaperOrchestra agents
sh bin/paper-factory share-ui | unshare-ui      # UI on your tailnet (tailscale serve, port 8443)
sh bin/paper-factory desktop-bundle --machine pc  # layout + mod for another computer (stdout tar.gz)
```

`--dry-run` runs through every stage without calling ELM. Use it to check that the board and Herdr status work.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "ELM_BASE_URL is missing" | Copy the API base URL from your ELM API key page into step 1 (Connect ELM). |
| Connectors say "Gentle Shell is not installed" | Install Node.js 22.19+, then run `sh install.sh` again. |
| Miro/FigureLabs sign-in never finishes | Press Connect on the computer running the app, not from another computer. |
| Editor: "This change would delete a locked item" | Press Undo: citations, equations and figures can't be deleted from the editor. |
| OpenAlex "refused the request" | Add a free `OPENALEX_API_KEY` from openalex.org/settings/api. |
| IEEE guidelines URL fails | ieee.org blocks automated fetches. Paste your conference's instructions under **3. Choose your venue > Other venue**. |
| "LaTeX compilation failed: ! …" | The error lines name the missing package or macro. Add a package with `~/.local/share/edinburgh-paper-factory/tools/tinytex-*/bin/*/tlmgr install <name>`. |
| Board stays empty | Run `sh bin/paper-factory desktop`. In Herdr, run `herdr-app check ~/.config/herdr-app/mods/paper-factory`. |
| No PDF preview | Run `sh install.sh` again (previews use the `pypdfium2` Python package). |
| Herdr desktop app has no **paper-factory** layout | Open the desktop app once (it creates its settings folder on first launch), then run `sh bin/paper-factory desktop` in the plugin folder. |
| Help > Check my computer shows ❌ LaTeX or Node.js | Press **Install missing tools**, or run `sh bin/paper-factory tools`. |

## Development

Branches: `main` is what students install (protected: changes arrive only through pull requests). Work happens on `dev` or on a branch from it, then a pull request `dev → main` releases it. Each release gets a tag (`v0.1.0`, ...), so a class can pin one: `herdr plugin install Nando0912/edinburgh-paper-factory --ref v0.1.0`.

```sh
sh install.sh                                   # venv + vendor/paper-orchestra + dependencies
uv pip install --python .venv/bin/python pytest
.venv/bin/pytest                                # vendor tests are skipped if vendor/ is missing
herdr plugin link "$PWD"    # local plugin (link skips the build step: run sh install.sh yourself)
```

Licence: [MIT](LICENSE). PaperOrchestra is Apache-2.0 and is cloned at install time, not redistributed.
