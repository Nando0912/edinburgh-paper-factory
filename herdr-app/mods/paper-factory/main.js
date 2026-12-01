// paper-factory: the Edinburgh Paper Factory panels for the `paper-factory` layout.
//
// props: { part: "launcher" | "board" | "links" | "preview" }
//   launcher  Streamlit UI status, open/start buttons, Run / Dry run (opens a terminal tab).
//   board     5 PaperOrchestra stage cards + Miro / FigureLabs / Overleaf connector cards,
//             read from <workspace>/.paper-factory/stages.json (written by app/orchestrator.py).
//   links     Overleaf / Miro / FigureLabs in the system browser (Herdr has no web view).
//   preview   PNG pages of output/final_paper.pdf, mirrored by the orchestrator into
//             mods/paper-factory/.preview/ (image() only loads from the app folder).
//
// install.sh writes mods/paper-factory/.install.json = { "root": "<plugin dir>" }.
// A remote install (`paper-factory desktop-bundle`, e.g. a MacBook over Tailscale) adds
//   "machine": the Herdr machine name of the PC that runs the pipeline,
//   "ui_url": where the browser reaches the Streamlit UI (e.g. https://<pc>.<tailnet>.ts.net),
//   "remote_app_home": that PC's herdr-app folder (its preview pages live there).
// Then every command and file read runs on that machine (`on:`), folders are polled (watchFolder
// is local only) and preview pages are copied into this app's folder for image().

import { View, div, image } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { appHome, checking, exec, props, readTextFile, run, spaces, theme, watchFolder } from "herdr";

const LOCAL_UI_URL = "http://localhost:8501";
const REMOTE_POLL_MS = 3000;
// Page names come from the other machine's index.json: never let one name a path.
const SAFE_PAGE = /^[A-Za-z0-9][A-Za-z0-9._-]*\.png$/;
const STAGES = [
  ["outline", "Outline"],
  ["literature", "Literature Review"],
  ["sections", "Section Writing"],
  ["plotting", "Plotting"],
  ["refinement", "Content Refinement"],
];
const CONNECTORS = [
  ["miro", "Miro", "https://miro.com/app/dashboard/"],
  ["figurelabs", "FigureLabs", "https://figurelabs.ai"],
  ["overleaf", "Overleaf", "https://www.overleaf.com/project"],
];
const SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];

// Only web links leave the window: a remote stages.json must not open local files or apps.
function safeUrl(url, fallback) {
  const ok = typeof url === "string" && (/^https:\/\/[^\s]+$/.test(url) || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/[^\s]*)?$/.test(url));
  return ok ? url : fallback;
}

async function openUrl(url) {
  if (!url) return;
  try {
    await exec("xdg-open", [url]);
  } catch {
    await exec("open", [url]);
  }
}

function stateColor(t, state) {
  return {
    working: t.working,
    blocked: t.blocked,
    done: t.done,
    error: t.ansi1,
    idle: t.idle,
    off: t.dim,
  }[state] ?? t.unknown;
}

function stateLabel(entry) {
  const s = entry?.state ?? "idle";
  return { blocked: "Needs you", working: "Working", done: "Done", error: "Error", idle: "Waiting", off: "Off" }[s] ?? s;
}

function button(id, label, onClick, t, primary = false) {
  return div()
    .id(id)
    .px(10)
    .py(5)
    .rounded(6)
    .text_size(12)
    .bg(primary ? t.solid : t.raised)
    .text_color(primary ? t.solid_foreground : t.foreground)
    .hover((s) => s.bg(primary ? t.accent : t.hover))
    .on_click(onClick)
    .child(label);
}

export default class PaperFactory extends View {
  init(_props, cx) {
    this.part = props()?.part ?? "board";
    this.root = null;
    this.on = null; // Herdr machine running the pipeline; null = this computer
    this.uiUrl = LOCAL_UI_URL;
    this.remoteAppHome = null;
    this.copied = new Set();
    this.workspace = null;
    this.stages = null;
    this.uiUp = false;
    this.preview = { pages: [] };
    this.page = 0;
    this.message = "";
    if (checking()) return;
    cx.spawn(async (cx) => {
      await this.locate();
      cx.notify();
      if (this.part === "board" || this.part === "links") this.watchStages(cx);
      if (this.part === "preview") this.watchPreview(cx);
      if (this.part === "launcher") {
        this.pollUi(cx);
        cx.timer.every(this.on ? 10000 : 5000, (cx) => this.pollUi(cx));
      }
    });
  }

  async locate() {
    const raw = await readTextFile(`${appHome()}/mods/paper-factory/.install.json`);
    let cfg = {};
    try {
      cfg = raw ? JSON.parse(raw) : {};
    } catch {
      cfg = {};
    }
    this.root = cfg.root ?? null;
    this.on = cfg.machine || null;
    this.uiUrl = cfg.ui_url || LOCAL_UI_URL;
    this.remoteAppHome = cfg.remote_app_home || null;
    if (!this.root) {
      this.message = "Not installed: run install.sh from the plugin folder.";
      return;
    }
    try {
      const r = await exec("sh", [`${this.root}/bin/paper-factory`, "workspace"], { on: this.on });
      this.workspace = r.stdout.trim() || null;
    } catch (e) {
      this.message = `Cannot reach the plugin: ${e}`;
    }
  }

  pollUi(cx) {
    cx.spawn(async (cx) => {
      let up = false;
      try {
        // Asked on the machine that runs the UI, so it also works before Tailscale Serve is on.
        if (!this.root) return;
      const r = await exec("sh", [`${this.root}/bin/paper-factory`, "health"], { on: this.on, timeout: 8000 });
        up = r.code === 0;
      } catch {
        up = false;
      }
      if (up !== this.uiUp) {
        this.uiUp = up;
        cx.notify();
      }
    });
  }

  async loadStages() {
    if (!this.workspace) return;
    const raw = await readTextFile(`${this.workspace}/.paper-factory/stages.json`, { on: this.on });
    try {
      this.stages = raw ? JSON.parse(raw) : null;
    } catch {
      // a write in progress; the next change reloads it
    }
  }

  // Watch `dir` (created first) and call reload on each change; if watching is refused
  // (Linux limits, reclaimed watches), fall back to polling every 10 s.
  follow(cx, dir, load, on = null) {
    // A failed read (machine not connected yet, file mid-write) must never stop the polling.
    const reload = async () => {
      try {
        await load();
      } catch {
        // retried on the next change or poll
      }
    };
    cx.spawn(async (cx) => {
      try {
        await exec("mkdir", ["-p", dir], { on });
      } catch {
        // reported by the watch below
      }
      await reload();
      cx.notify();
      if (on) {
        // watchFolder only sees this computer: poll the remote machine instead, one read at a time.
        let busy = false;
        cx.timer.every(REMOTE_POLL_MS, (cx) => {
          if (busy) return;
          busy = true;
          cx.spawn(async (cx) => {
            try {
              await reload();
            } finally {
              busy = false;
            }
            cx.notify();
          });
        });
        return;
      }
      for (;;) {
        try {
          await watchFolder(dir);
        } catch {
          cx.timer.every(10000, (cx) => cx.spawn(async (cx) => { await reload(); cx.notify(); }));
          return;
        }
        await reload();
        cx.notify();
      }
    });
  }

  watchStages(cx) {
    if (!this.workspace) return;
    this.follow(cx, `${this.workspace}/.paper-factory`, () => this.loadStages(), this.on);
  }

  previewDir() {
    return `${this.on ? this.remoteAppHome : appHome()}/mods/paper-factory/.preview`;
  }

  // image() only loads from this app's folder: remote pages are copied into .preview-remote/.
  imagePath(name) {
    return this.on ? `mods/paper-factory/.preview-remote/${name}` : `mods/paper-factory/.preview/${name}`;
  }

  async fetchRemotePage(name) {
    if (!this.on || this.copied.has(name)) return;
    const local = `${appHome()}/mods/paper-factory/.preview-remote`;
    if (!SAFE_PAGE.test(name)) return;
    const script = 'case "$4" in ""|.*|*[!A-Za-z0-9._-]*|*[!g]) exit 3;; esac; case "$4" in *.png) ;; *) exit 3;; esac; mkdir -p "$3" && hc exec --on "$1" base64 "$2" | base64 --decode > "$3/$4.part" && [ -s "$3/$4.part" ] && mv "$3/$4.part" "$3/$4"';
    try {
      const r = await exec("sh", ["-c", script, "sh", this.on, `${this.previewDir()}/${name}`, local, name], { timeout: 60000 });
      if (r.code === 0) this.copied.add(name);
    } catch {
      // the next poll retries
    }
  }

  // Keep only the current render's pages in .preview-remote (each render has new names).
  async pruneRemotePages() {
    const key = this.preview.pages.join(" ");
    if (key === this.prunedFor) return;
    this.prunedFor = key;
    this.copied = new Set([...this.copied].filter((n) => this.preview.pages.includes(n)));
    const prune = 'cd "$1" 2>/dev/null || exit 0; for f in *.png *.part; do [ -e "$f" ] || continue; case " $2 " in *" $f "*) ;; *) rm -f -- "$f";; esac; done';
    try {
      await exec("sh", ["-c", prune, "sh", `${appHome()}/mods/paper-factory/.preview-remote`, key]);
    } catch {
      // best effort
    }
  }

  async loadPreview() {
    if (this.on && !this.remoteAppHome) return;
    const raw = await readTextFile(`${this.previewDir()}/index.json`, { on: this.on });
    try {
      this.preview = raw ? JSON.parse(raw) : { pages: [] };
    } catch {
      this.preview = { pages: [] };
    }
    this.preview.pages = (this.preview.pages ?? []).filter((n) => SAFE_PAGE.test(n));
    this.page = Math.min(this.page, Math.max(0, this.preview.pages.length - 1));
    const name = this.preview.pages[this.page];
    if (name) await this.fetchRemotePage(name);
    if (this.on) await this.pruneRemotePages();
  }

  goto(cx, page) {
    const pages = this.preview.pages ?? [];
    this.page = Math.max(0, Math.min(pages.length - 1, page));
    cx.notify();
    cx.spawn(async (cx) => {
      await this.fetchRemotePage(pages[this.page]);
      cx.notify();
    });
  }

  watchPreview(cx) {
    this.follow(cx, this.previewDir(), () => this.loadPreview(), this.on);
  }

  // Terminals run where the pipeline lives: on the remote machine, in its Paper Factory space.
  newTerminal(name, argv) {
    if (!this.on) {
      run("tab.new", { name, folder: this.workspace ?? undefined, argv });
      return;
    }
    const space = spaces().find((s) => s.machine === this.on && s.name === "Paper Factory")
      ?? spaces().find((s) => s.machine === this.on);
    if (space) run("tab.new", { name, space: space.id, folder: this.workspace ?? undefined, argv });
    else run("space.new", { name: "Paper Factory", machine: this.on, folder: this.workspace ?? undefined, argv });
  }

  openTerminal(args, name) {
    if (!this.root) return;
    this.newTerminal(name, ["sh", `${this.root}/bin/paper-factory`, ...args]);
  }

  render(cx) {
    const t = theme();
    const body = {
      launcher: () => this.renderLauncher(t),
      board: () => this.renderBoard(t),
      links: () => this.renderLinks(t),
      preview: () => this.renderPreview(t),
    }[this.part]?.() ?? div().child(`Unknown part ${this.part}`);
    return v_flex().id("root").size_full().bg(t.surface).p(12).gap(8).text_color(t.foreground).child(body);
  }

  heading(t, title, subtitle) {
    return v_flex()
      .gap(2)
      .child(div().text_size(13).font_semibold().child(title))
      .when(Boolean(subtitle), (el) => el.child(div().text_size(11).text_color(t.muted).truncate().child(subtitle)));
  }

  renderLauncher(t) {
    return v_flex()
      .gap(8)
      .child(this.heading(t, "Edinburgh Paper Factory", this.workspace ?? this.message))
      .child(
        h_flex()
          .gap(6)
          .items_center()
          .child(div().w(8).h(8).rounded(4).bg(this.uiUp ? t.done : t.dim))
          .child(div().text_size(12).text_color(t.muted).truncate()
            .child(this.uiUp ? `UI running${this.on ? ` on ${this.on}` : ""}: ${this.uiUrl}` : "UI stopped")),
      )
      .child(
        h_flex()
          .gap(6)
          .flex_wrap()
          .child(button("open-ui", "Open Upload & Connectors", () => openUrl(safeUrl(this.uiUrl, LOCAL_UI_URL)), t, true))
          .when(!this.uiUp && Boolean(this.root), (el) =>
            el.child(button("start-ui", "Start UI", () => exec("sh", [`${this.root}/bin/paper-factory`, "ui", "--detach"], { on: this.on }), t)),
          ),
      )
      .child(
        h_flex()
          .gap(6)
          .flex_wrap()
          .child(button("run", "Run pipeline", () => this.openTerminal(["run"], "PaperOrchestra"), t, true))
          .child(button("dry", "Dry run", () => this.openTerminal(["run", "--dry-run"], "Dry run"), t))
          .child(button("shell", "gentle-shell", () => this.newTerminal("gentle-shell", ["gentle-shell"]), t)),
      );
  }

  card(t, id, label, entry, onClick) {
    const state = entry?.state ?? "idle";
    const color = stateColor(t, state);
    const mark =
      state === "working"
        ? div().text_color(color).frames(SPINNER, 90)
        : div().w(8).h(8).rounded(4).bg(color);
    return v_flex()
      .id(id)
      .flex_1()
      .min_w(130)
      .p(8)
      .gap(4)
      .rounded(8)
      .bg(t.background)
      .border(1)
      .border_color(state === "blocked" ? t.blocked : t.border)
      .when(Boolean(onClick), (el) => el.hover((s) => s.bg(t.hover)).on_click(onClick))
      .child(h_flex().gap(6).items_center().child(mark).child(div().text_size(12).font_semibold().truncate().child(label)))
      .child(div().text_size(11).text_color(color).child(stateLabel(entry)))
      .when(Boolean(entry?.msg), (el) => el.child(div().text_size(10).text_color(t.muted).truncate().child(entry.msg)));
  }

  renderBoard(t) {
    const data = this.stages ?? { stages: {}, connectors: {}, root: { state: "idle" } };
    const root = data.root ?? {};
    const stageCards = STAGES.map(([id, label]) => this.card(t, `stage-${id}`, label, data.stages?.[id]));
    const connectorCards = CONNECTORS.map(([id, label, fallback]) => {
      const entry = data.connectors?.[id] ?? { state: "off" };
      return this.card(t, `conn-${id}`, label, entry, () => openUrl(safeUrl(entry.url, fallback)));
    });
    return v_flex()
      .gap(8)
      .size_full()
      .overflow_y_scrollbar()
      .child(this.heading(t, `Pipeline: ${stateLabel(root)}`, root.msg ?? "Upload the four inputs, then press Run pipeline"))
      .child(h_flex().gap(6).flex_wrap().children(stageCards))
      .child(div().text_size(11).text_color(t.muted).child("Connectors"))
      .child(h_flex().gap(6).flex_wrap().children(connectorCards));
  }

  renderLinks(t) {
    const conn = this.stages?.connectors ?? {};
    return v_flex()
      .gap(8)
      .child(this.heading(t, "Live views", "Open in your browser"))
      .child(
        h_flex()
          .gap(6)
          .flex_wrap()
          .children(CONNECTORS.map(([id, label, fallback]) => button(`link-${id}`, label, () => openUrl(safeUrl(conn[id]?.url, fallback)), t))),
      );
  }

  renderPreview(t) {
    const pages = this.preview.pages ?? [];
    if (!pages.length) {
      return v_flex()
        .size_full()
        .items_center()
        .justify_center()
        .text_color(t.muted)
        .text_size(12)
        .child("The compiled paper appears here after Content Refinement.");
    }
    const page = pages[this.page];
    return v_flex()
      .size_full()
      .gap(6)
      .child(
        h_flex()
          .gap(6)
          .items_center()
          .child(button("prev", "‹", (_e, cx) => this.goto(cx, this.page - 1), t))
          .child(div().text_size(12).text_color(t.muted).child(`Page ${this.page + 1} / ${pages.length}`))
          .child(button("next", "›", (_e, cx) => this.goto(cx, this.page + 1), t))
          .child(div().flex_1())
          .when(!this.on, (el) => el.child(button("pdf", "Open PDF", () => this.preview.pdf && openUrl(this.preview.pdf), t))),
      )
      .child(
        div()
          .flex_1()
          .min_h(0)
          .rounded(6)
          .bg(t.background)
          .child(image(this.imagePath(page)).size_full()),
      );
  }
}
