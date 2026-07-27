// BetterAI dashboard shell: hash router, fetch helpers, stats strip.
// Global-state + full re-render on purpose (no hooks, no build step):
// one state object, `update()` re-renders the tree — predictable and
// small at this app's scale.
import { h, render } from "preact";
import htm from "htm";
import { SkillsPage } from "/pages/skills.js";
import { LogsPage } from "/pages/logs.js";
import { DoctorPage } from "/pages/doctor.js";
import { SetupPage } from "/pages/setup.js";

export const html = htm.bind(h);

// Hash routes are #/<page> or #/<page>/<param> (e.g. #/setup/<session>).
function parseHash() {
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  return { page: parts[0] || "skills", param: parts.slice(1).join("/") || null };
}

export const state = {
  page: parseHash().page,
  pageParam: parseHash().param,
  stats: null,
  error: null, // last {error, message} envelope, shown as a banner
  skills: { rows: null, query: "", type: "", detail: null, tab: "rendered", raw: null, form: null, saving: false, notice: null },
  logs: { events: null, total: 0, eventType: "", session: "", expanded: {}, hookErrors: null },
  doctor: { report: null, running: false },
  setup: {
    session: null, detect: null, step: "welcome", busy: null, sse: null,
    chat: [], dirty: {}, keyInput: "", lastSeq: 0, initFailed: false, sseDown: false,
    answers: { judge_model: "", prompt_improver_model: "", granularity: "none", memory_provider: "none", clients: ["claude", "codex"] },
  },
};

export function update(mutate) {
  if (mutate) mutate(state);
  render(App(), document.getElementById("app"));
}

// Fetch helper: resolves JSON on 2xx, throws the server's typed
// envelope ({error: "BAI-xxx", message}) otherwise so callers surface
// it verbatim — never a silent fallback.
export async function api(path, options = {}) {
  if (options.body !== undefined && typeof options.body !== "string") {
    options = { ...options, body: JSON.stringify(options.body), headers: { "Content-Type": "application/json", ...options.headers } };
  }
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({ error: "UI", message: `non-JSON response (${response.status})` }));
  if (!response.ok) throw body;
  return body;
}

export function showError(envelope) {
  update((s) => { s.error = envelope; });
}

const PAGES = { skills: SkillsPage, logs: LogsPage, doctor: DoctorPage, setup: SetupPage };

function App() {
  const Page = PAGES[state.page] || SkillsPage;
  return html`
    <header>
      <span class="brand">BetterAI</span>
      <nav>
        ${Object.keys(PAGES).map((name) => html`
          <a href="#/${name}" class=${state.page === name ? "active" : ""}>${name}</a>`)}
      </nav>
    </header>
    ${StatsStrip()}
    ${state.error && html`
      <div class="banner error" onclick=${() => update((s) => { s.error = null; })}>
        <b>${state.error.error}</b> ${state.error.message} <span class="dismiss">dismiss</span>
      </div>`}
    <main>${Page()}</main>
  `;
}

function StatsStrip() {
  const stats = state.stats;
  if (!stats) return html`<div class="stats" />`;
  const chips = [
    ["prompts served · 7d", stats.prompts_served_7d],
    ["skills served · 7d", stats.skills_served_7d],
    ["gate denials · 7d", stats.gate_denials_7d],
    ["hook errors · 24h", stats.hook_errors_24h],
    ["corpus", `${stats.corpus.rules} rules / ${stats.corpus.skills} skills`],
    ["plan cache · 7d", `${stats.plan_cache.hits_7d}/${stats.plan_cache.serves_7d} hits`],
  ];
  return html`
    <div class="stats">
      ${chips.map(([label, value]) => html`
        <div class="chip"><span class="value">${value}</span><span class="label">${label}</span></div>`)}
    </div>`;
}

window.addEventListener("hashchange", () => {
  const { page, param } = parseHash();
  // Leaving setup closes the wizard's SSE stream so it can't leak/multiply.
  if (state.page === "setup" && page !== "setup" && state.setup.sse) {
    state.setup.sse.close();
    state.setup.sse = null;
  }
  update((s) => { s.page = page; s.pageParam = param; s.error = null; });
});

api("/api/local/stats").then((stats) => update((s) => { s.stats = stats; })).catch(() => {});
update();
