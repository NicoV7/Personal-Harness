// Setup wizard: step rail + step card on the left, agent chat on the
// right. Steps auto-skip from /api/local/setup/detect after every
// action, so work done out-of-band (CLI, agent tools) advances the
// wizard too. The SSE channel replays the session journal: `say` fills
// the chat, `prefill` fills untouched fields, `goto` navigates.
import { html, api, state, update, showError } from "/app.js";
import { marked } from "/vendor/marked.js";
import { sanitizeHtml } from "/vendor/sanitize.js";

export const STEPS = [
  { id: "welcome", title: "Welcome", done: () => false },
  { id: "prereqs", title: "Docker", done: (d) => ok(d, "docker") },
  { id: "openrouter_key", title: "OpenRouter key", done: (d) => ok(d, "key-present") },
  { id: "judge_model", title: "Judge model", done: (d) => ok(d, "env") && !!d.judge_model },
  { id: "install", title: "Install", done: (d) => ok(d, "env") },
  { id: "start", title: "Start stack", done: (d) => ok(d, "server-health") },
  { id: "harness", title: "Wire clients", done: (d) => ok(d, "client-claude") || ok(d, "client-codex") },
  { id: "verify", title: "Verify", done: (d) => d.failures === 0 },
  { id: "done", title: "Done", done: () => false },
];

const ok = (detect, id) => (detect?.checks || []).some((c) => c.id === id && c.ok);

export function SetupPage() {
  const s = state.setup;
  // initFailed stops the auto-init loop: a transient host-API failure used to
  // re-enter init() every render, hammering /session behind a flashing banner.
  if (!s.session && !s.busy && !s.initFailed) init();
  return html`
    <div class="wizard">
      <div class="wizard-main">
        ${StepRail(s)}
        <section class="step-card">${StepCard(s)}</section>
      </div>
      <aside class="agent-chat">
        <h3>Agent</h3>
        ${s.sseDown && html`<p class="muted">agent link reconnecting…</p>`}
        ${s.chat.length === 0 && html`<p class="muted">Messages from your agent appear here. You can also just complete the steps yourself.</p>`}
        ${s.chat.map((text) => html`<div class="chat-msg" dangerouslySetInnerHTML=${{ __html: sanitizeHtml(marked.parse(text)) }} />`)}
      </aside>
    </div>`;
}

function StepCard(s) {
  if (s.initFailed)
    return html`<p class="muted">Couldn't reach the setup service.</p>
      <button onclick=${() => init()}>Retry</button>`;
  if (!s.detect) return html`<p class="muted">detecting…</p>`;
  return StepBody(s);
}

function StepRail(s) {
  return html`
    <nav class="step-rail">
      ${STEPS.map((step) => html`
        <a class=${s.step === step.id ? "active" : s.detect && step.done(s.detect) ? "done" : ""}
           onclick=${() => update((st) => { st.setup.step = step.id; })}>
          ${s.detect && step.done(s.detect) ? "✓ " : ""}${step.title}
        </a>`)}
    </nav>`;
}

function StepBody(s) {
  const d = s.detect;
  const busy = s.busy;
  switch (s.step) {
    case "welcome":
      return html`
        <h2>Set up BetterAI</h2>
        <p>This wizard installs the local stack, connects your OpenRouter key, and wires your coding agents. Detected steps are skipped automatically.</p>
        ${d.failures === 0
          ? html`<p class="tag ok">already set up</p><button onclick=${() => (location.hash = "#/skills")}>Open dashboard</button>`
          : html`<button onclick=${() => advance()}>Start</button>`}`;
    case "prereqs":
      return html`
        <h2>Docker</h2>
        <p>BetterAI runs its stack in Docker. ${ok(d, "docker") ? "Docker is installed." : "Docker was not found on your PATH."}</p>
        ${!ok(d, "docker") && html`<p><a href="https://docs.docker.com/get-docker/" target="_blank" rel="noreferrer">Install Docker Desktop ↗</a></p>`}
        <button onclick=${() => refresh()} disabled=${busy}>Re-check</button>
        ${ok(d, "docker") && html`<button onclick=${() => advance()}>Continue</button>`}`;
    case "openrouter_key":
      return html`
        <h2>OpenRouter API key</h2>
        <p>BetterAI uses OpenRouter for retrieval embeddings and the judge model.</p>
        <p><a href="https://openrouter.ai/settings/keys" target="_blank" rel="noreferrer">Create a key on openrouter.ai ↗</a> then paste it below — it is stored locally (0600) and never leaves this machine except to call OpenRouter.</p>
        <input type="password" placeholder="sk-or-…" value=${s.keyInput}
               oninput=${(e) => update((st) => { st.setup.keyInput = e.target.value; })} />
        <button disabled=${busy || !s.keyInput.trim()} onclick=${saveKey}>${busy === "key" ? "validating…" : "Save key"}</button>`;
    case "judge_model": {
      const suggested = ["anthropic/claude-sonnet-5", "openai/gpt-5.2", "google/gemini-3-pro"];
      return html`
        <h2>Judge model</h2>
        <p>The OpenRouter model that judges eval runs and powers prompt improvement.</p>
        <div class="chips">${suggested.map((m) => html`
          <button class="chip-btn" onclick=${() => setAnswer("judge_model", m)}>${m}</button>`)}</div>
        <input placeholder="provider/model" value=${s.answers.judge_model}
               oninput=${(e) => setAnswer("judge_model", e.target.value)} />
        <button disabled=${!s.answers.judge_model.trim()} onclick=${() => advance()}>Continue</button>`;
    }
    case "install":
      return html`
        <h2>Install</h2>
        <p>Writes <code>~/.betterai</code>: config, token, compose file, hooks, bridge. Re-running is safe — the previous .env is backed up.</p>
        <button disabled=${busy} onclick=${runInstall}>${busy === "install" ? "installing…" : "Run install"}</button>`;
    case "start":
      return html`
        <h2>Start the stack</h2>
        <p>Runs <code>docker compose up</code> for the server, redis, and postgres. The first run pulls images and can take a few minutes.</p>
        <button disabled=${busy} onclick=${runStart}>${busy === "start" ? "starting… (image pull can take minutes)" : "Start"}</button>`;
    case "harness": {
      const clients = s.answers.clients;
      return html`
        <h2>Wire your agents</h2>
        <p>Adds hooks and MCP registration so Claude Code / Codex use BetterAI automatically.</p>
        ${["claude", "codex"].map((name) => html`
          <label class="check"><input type="checkbox" checked=${clients.includes(name)}
            onchange=${(e) => toggleClient(name, e.target.checked)} /> ${name}</label>`)}
        <button disabled=${busy || clients.length === 0} onclick=${runHarness}>${busy === "harness" ? "wiring…" : "Wire clients"}</button>`;
    }
    case "verify":
      return html`
        <h2>Verify</h2>
        <p class=${d.failures ? "tag warn" : "tag ok"}>${d.failures ? `${d.failures} failing` : "all checks pass"}</p>
        <table class="doctor"><tbody>
          ${d.checks.map((check) => html`
            <tr><td><span class="tag ${check.ok ? "ok" : check.advisory ? "warn" : "fail"}">${check.ok ? "ok" : check.advisory ? "warn" : "fail"}</span></td>
            <td><b>${check.label}</b>${!check.ok && check.fix_hint && html`<div class="fix">fix: <code>${check.fix_hint}</code></div>`}</td></tr>`)}
        </tbody></table>
        <button onclick=${() => refresh()} disabled=${busy}>Re-check</button>
        ${d.failures === 0 && html`<button onclick=${() => advance()}>Continue</button>`}`;
    case "done":
      return html`
        <h2>You're set up</h2>
        <p>The skills dashboard is your control plane: browse and edit skills, watch logs, re-run doctor.</p>
        <button onclick=${() => (location.hash = "#/skills")}>Open dashboard</button>`;
    default:
      return html`<p class="muted">unknown step</p>`;
  }
}

async function init() {
  update((st) => { st.setup.busy = "init"; st.setup.initFailed = false; });
  try {
    const session = state.pageParam || (await api("/api/local/setup/session", { method: "POST" })).session_id;
    const detect = await api("/api/local/setup/detect");
    update((st) => {
      st.setup.session = session;
      st.setup.detect = detect;
      st.setup.step = firstOpenStep(detect);
      st.setup.busy = null;
    });
    // Put the session id in the URL so a reload reattaches to this session
    // instead of minting a new one (which orphaned the journal and lost typed
    // answers). Setting the hash fires hashchange -> re-render; session is
    // already set, so init() does not re-run.
    if (!state.pageParam) location.hash = `#/setup/${session}`;
    postState();
    listen(session);
  } catch (err) {
    showError(err);
    update((st) => { st.setup.busy = null; st.setup.initFailed = true; });
  }
}

function listen(session) {
  closeSse();
  const source = new EventSource(`/api/local/setup/${session}/events`);
  source.onmessage = (message) => {
    const event = JSON.parse(message.data);
    // Dedupe replays: the browser reconnects with Last-Event-ID, but guard
    // client-side too so a re-delivered journal never doubles the chat.
    if (typeof event.seq === "number" && event.seq <= state.setup.lastSeq) return;
    update((st) => {
      const s = st.setup;
      if (typeof event.seq === "number") s.lastSeq = event.seq;
      s.sseDown = false;
      if (event.type === "say" || event.type === "status") s.chat.push(event.text);
      if (event.type === "prefill") mergeAnswers(s, event.fields);
      if (event.type === "goto" && event.step) s.step = event.step;
      if (event.type === "step") {
        if (event.step) s.step = event.step;
        mergeAnswers(s, event.state?.answers); // rehydrate on reload/reconnect
      }
    });
    if (["prefill", "goto", "step"].includes(event.type)) refresh();
  };
  source.onerror = () => {
    // EventSource auto-reconnects; surface a muted indicator so a dead backend
    // mid-setup is visible rather than a silently frozen card.
    update((st) => { st.setup.sseDown = true; });
  };
  update((st) => { st.setup.sse = source; });
}

function mergeAnswers(s, fields) {
  for (const [field, value] of Object.entries(fields || {})) {
    // clients is stored as a comma-string in state.json; the live value is an
    // array driven by detection, so never overwrite it from a merge.
    if (field !== "clients" && !s.dirty[field] && field in s.answers) s.answers[field] = value;
  }
}

function closeSse() {
  if (state.setup.sse) {
    state.setup.sse.close();
    update((st) => { st.setup.sse = null; });
  }
}

function firstOpenStep(detect) {
  const open = STEPS.find((step) => step.id !== "welcome" && step.id !== "done" && !step.done(detect));
  return open ? open.id : "done";
}

function setAnswer(field, value) {
  update((st) => { st.setup.answers[field] = value; st.setup.dirty[field] = true; });
}

function toggleClient(name, on) {
  update((st) => {
    const c = new Set(st.setup.answers.clients);
    on ? c.add(name) : c.delete(name);
    st.setup.answers.clients = [...c];
    st.setup.dirty.clients = true;
  });
}

async function refresh() {
  try {
    const detect = await api("/api/local/setup/detect");
    update((st) => { st.setup.detect = detect; });
  } catch (err) {
    showError(err);
  }
}

async function advance() {
  await refresh();
  update((st) => { st.setup.step = firstOpenStep(st.setup.detect); });
  postState();
}

function postState() {
  const s = state.setup;
  if (!s.session || !s.detect) return;
  const completed = STEPS.filter((step) => step.done(s.detect)).map((step) => step.id);
  const { clients, ...answers } = s.answers;
  api(`/api/local/setup/${s.session}/state`, {
    method: "POST",
    body: { step: s.step, completed, answers: { ...answers, clients: clients.join(",") } },
  }).catch(() => {}); // state sync is advisory; the journal is authoritative
}

async function action(name, fn) {
  update((st) => { st.setup.busy = name; });
  try {
    await fn();
    update((st) => { st.setup.busy = null; });
    await advance();
  } catch (err) {
    showError(err);
    update((st) => { st.setup.busy = null; });
  }
}

const saveKey = () =>
  action("key", async () => {
    await api("/api/local/setup/key", { method: "POST", body: { key: state.setup.keyInput.trim() } });
    update((st) => { st.setup.keyInput = ""; });
  });

const runInstall = () =>
  action("install", () =>
    api("/api/local/setup/install", {
      method: "POST",
      body: {
        session_id: state.setup.session,
        judge_model: state.setup.answers.judge_model.trim(),
        granularity: state.setup.answers.granularity,
        memory_provider: state.setup.answers.memory_provider,
        prompt_improver_model: state.setup.answers.prompt_improver_model,
      },
    }));

const runStart = () => action("start", () => api("/api/local/setup/start", { method: "POST" }));

const runHarness = () =>
  action("harness", () =>
    api("/api/local/setup/harness", {
      method: "POST",
      body: { action: "on", clients: state.setup.answers.clients },
    }));
