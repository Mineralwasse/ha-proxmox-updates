const POLL_IDLE_MS = 15_000;
const POLL_ACTIVE_MS = 3_000;
const MAX_MAINTENANCE_TARGETS = 64;
const TARGET_GROUPS = [
  ["host", "Proxmox Host", null],
  ["lxc", "LXC-Container", "lxcs"],
  ["vm", "Virtuelle Maschinen", "vms"],
  ["docker", "Docker-Compose-Stacks", "docker"],
];
const ACTION_LABELS = {
  check: "Update-Prüfung",
  update: "Aktualisierung",
  reboot: "Neustart",
  preview: "Update-Vorschau",
  plan: "Wartungsplan",
  "execute-plan": "Geplante Wartung",
  rollback: "Image-Rollback",
};
const JOB_LABELS = {
  sending: "Wird angefragt",
  retrieving: "Wird abgerufen",
  queued: "Wartet",
  running: "Läuft",
  succeeded: "Abgeschlossen",
  failed: "Fehlgeschlagen",
  unknown: "Ergebnis unbekannt",
};
const FILTERS = [
  ["all", "Alle"],
  ["updates", "Updates"],
  ...TARGET_GROUPS.map(([kind, label]) => [kind, label]),
];
const CSS = `
  :host {
    display: block; min-height: 100%; padding: 18px 20px 48px; box-sizing: border-box;
    background: var(--primary-background-color, #101722);
    color: var(--primary-text-color, #f1f5f9);
    font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    --pve-accent: var(--primary-color, #e57000);
  }
  .wrap { max-width: 1280px; margin: auto; }
  .hero, .card, .job {
    background: var(--card-background-color, #1e293b);
    border: 1px solid var(--divider-color, #445167);
    border-radius: 14px; padding: 16px;
  }
  .hero { border-top: 3px solid var(--pve-accent); margin-bottom: 16px; }
  .card.has-update { border-color: var(--pve-accent); }
  .top, .toolbar, .card-head, .metric-label {
    display: flex; justify-content: space-between; align-items: flex-start; gap: 10px;
  }
  .top, .toolbar { align-items: center; flex-wrap: wrap; }
  .toolbar { margin: 14px 0; justify-content: flex-start; }
  h1, h2, h3, p { margin: 0; }
  h1 { font-size: 1.55rem; }
  h2 { font-size: 1.1rem; margin: 20px 0 8px; }
  h3 { font-size: 1rem; }
  .meta, .sub { font-size: .86rem; color: var(--secondary-text-color, #c0c9d6); }
  .meta { margin-top: 6px; }
  .hero .actions { margin-top: 10px; }
  .actions, .pills { display: flex; gap: 7px; flex-wrap: wrap; align-items: center; }
  button, select, input, .link {
    font: inherit; color: inherit; background: transparent; padding: 6px 10px;
    border: 1px solid var(--divider-color, #526078); border-radius: 8px;
  }
  button, .link, select { cursor: pointer; }
  button:disabled { opacity: .48; cursor: default; }
  button[aria-pressed="true"], button.primary { border-color: var(--pve-accent); font-weight: 650; }
  :is(button, input, select, a):focus-visible { outline: 2px solid var(--pve-accent); outline-offset: 2px; }
  select option { color: var(--primary-text-color, #f1f5f9); background: var(--card-background-color, #1e293b); }
  label { display: flex; align-items: center; gap: 8px; }
  .badge, .pill { font-size: .82rem; padding: 3px 8px; border: 1px solid currentColor; border-radius: 9px; }
  .ok { color: var(--success-color, #42aa62); }
  .notice { color: var(--pve-accent); }
  .error { color: var(--error-color, #ef6868); }
  .muted { color: var(--secondary-text-color, #c0c9d6); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 290px), 1fr)); gap: 12px; }
  .card { display: grid; align-content: start; gap: 9px; overflow-wrap: anywhere; }
  .card-head .badge { flex-shrink: 0; max-width: 50%; text-align: center; }
  .metric-label { font-size: .85rem; }
  progress, meter { display: block; inline-size: 100%; accent-color: var(--pve-accent); }
  pre { margin: 6px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 15rem; overflow: auto; }
  .job { margin: 10px 0; display: grid; gap: 7px; }
  .error-line { margin: 9px 0; white-space: pre-wrap; overflow-wrap: anywhere; }
  .empty { color: var(--secondary-text-color, #c0c9d6); margin: 20px 0; }
  [hidden] { display: none !important; }
  @media (max-width: 600px) {
    :host { padding: 12px; }
    .toolbar input, .top label { max-width: 100%; min-width: 0; }
  }
`;

function element(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function safeReleaseUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function badge(text, variant = "muted") {
  return element("span", text, `badge ${variant}`);
}

function button(label, run, primary = false) {
  const item = element("button", label, primary ? "primary" : undefined);
  item.type = "button";
  item.addEventListener("click", run);
  return item;
}

function backupAge(days, state) {
  if (state === "missing") return "kein Backup gefunden";
  if (typeof days !== "number" || !Number.isFinite(days) || days < 0) return "unbekannt";
  return `${new Intl.NumberFormat(undefined, {maximumFractionDigits: 1}).format(days)} Tage`;
}

function pbsBackupLabel(backup) {
  if (!backup) return null;
  const states = {
    verified: "verifiziert", failed: "Verifikation fehlgeschlagen", unverified: "nicht verifiziert",
    unconfirmed: "Zuordnung fehlt", mismatch: "Zuordnung stimmt nicht überein",
    missing: "kein passender Snapshot", unavailable: "nicht verfügbar",
  };
  const state = Object.hasOwn(states, backup.state) ? states[backup.state] : "Status unbekannt";
  const components = [backup.storage, backup.age_days != null ? backupAge(backup.age_days) : null, state];
  return `PBS: ${components.filter(Boolean).join(" · ")}`;
}

function formatDate(value) {
  if (!value) return "noch keine";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "unbekannt" : date.toLocaleString();
}

function targetList(status) {
  return TARGET_GROUPS.flatMap(([kind, , key]) => {
    const entries = key ? Object.entries(status?.[key] || {}) : [["host", status?.host]];
    return entries
      .filter(([, info]) => info && typeof info === "object")
      .map(([id, info]) => ({
        kind,
        id: kind === "host" ? "host" : `${kind}/${id}`,
        name: info.label || info.name || (kind === "host" ? "Proxmox Host" : id),
        info,
      }));
  });
}

function targetState(info, online, checked) {
  if (!online) return ["Nicht verfügbar", "muted"];
  if (info.inspection_state === "stopped") return ["Gestoppt", "muted"];
  if (info.inspection_state === "unsupported") return ["Nicht unterstützt", "muted"];
  if (info.error || info.inspection_state === "failed") return ["Prüfung fehlgeschlagen", "error"];
  if (info.inspection_state === "unknown" || info.available === false) return ["Prüfstand unbekannt", "muted"];
  if (!checked || info.stale !== false || info.available !== true) return ["Prüfstand unbekannt oder veraltet", "muted"];
  if (info.update_available === true) return [`${info.updates || 1} Update(s)`, "notice"];
  if (info.update_available === false) return ["Aktuell", "ok"];
  return ["Update-Status unbekannt", "muted"];
}

function nodeState(node, targets) {
  const status = node?.status;
  if (!node?.online) return [node ? "Knoten nicht erreichbar" : "Knotenstatus unbekannt", "muted"];
  if (!status || !targets.length) return ["Keine Prüfdaten", "muted"];
  if (status.updating) return ["Wartungsauftrag läuft", "notice"];
  if (status.checking) return ["Prüfung läuft", "notice"];
  if (status.active_job) return ["Auftrag läuft", "notice"];
  if (status.last_error) return ["Letzter Auftrag fehlgeschlagen", "error"];
  const checkable = targets.filter(({info}) => !["stopped", "unsupported"].includes(info.inspection_state));
  const complete = Boolean(status.last_check) && !status.stale && checkable.length > 0 && checkable.every(({info}) =>
    info.available === true && info.stale === false && !info.error &&
    !["failed", "unknown"].includes(info.inspection_state) &&
    typeof info.update_available === "boolean"
  );
  const updates = status.stale ? 0 :
    targets.filter(({info}) => info.available && !info.stale && !info.error && info.update_available).length;
  if (!complete) {
    return [updates ? `${updates} Ziele mit Updates · Prüfung unvollständig` : "Prüfung unvollständig", "muted"];
  }
  if (updates) return [`${updates} Ziele mit Updates`, "notice"];
  return [checkable.length === targets.length ? "Alles aktuell" : "Prüfbare Ziele aktuell", "ok"];
}

function meter(label, percent, description) {
  if (typeof percent !== "number" || !Number.isFinite(percent)) return null;
  const wrapper = element("div");
  const caption = element("div", undefined, "metric-label");
  caption.append(element("span", label), element("span", description || `${percent} %`));
  const value = element("meter");
  value.min = 0;
  value.max = 100;
  value.value = percent;
  value.setAttribute("aria-label", label);
  wrapper.append(caption, value);
  return wrapper;
}

function progressBar(value, label) {
  const progress = element("progress");
  progress.max = 100;
  if (typeof value === "number" && Number.isFinite(value)) progress.value = value;
  progress.setAttribute("aria-label", label);
  return progress;
}

function jobActive(job) {
  return job && !["succeeded", "failed", "unknown"].includes(job.state);
}

class ProxmoxUpdatesPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: "open"});
    this._nodes = [];
    this._selectedEntry = null;
    this._jobs = new Map();
    this._maintenanceSelections = new Map();
    this._filter = "all";
    this._search = "";
    this._epoch = 0;
    this._buildView();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._schedule(0);
  }

  connectedCallback() {
    this._render();
    this._schedule(0);
  }

  disconnectedCallback() {
    clearTimeout(this._timer);
    this._timer = null;
    this._polling = false;
    this._epoch += 1;
  }

  _buildView() {
    const style = element("style", CSS);
    const wrap = element("main", undefined, "wrap");
    const header = element("header", undefined, "hero");
    const top = element("div", undefined, "top");
    const heading = element("h1", "Proxmox Center");
    const nodeLabel = element("label", "Knoten");
    this._selector = element("select");
    this._selector.addEventListener("change", () => {
      this._selectedEntry = this._selector.value;
      this._render();
    });
    nodeLabel.append(this._selector);
    this._meta = element("p", undefined, "meta");
    this._headerActions = element("div", undefined, "actions");
    top.append(heading, nodeLabel);
    header.append(top, this._meta, this._headerActions);

    this._notice = element("p", undefined, "error error-line");
    this._notice.setAttribute("role", "status");
    this._jobView = element("div");
    this._jobView.setAttribute("aria-live", "polite");
    const toolbar = element("div", undefined, "toolbar");
    this._tabs = FILTERS.map(([key, label]) => {
      const tab = button(label, () => {
        this._filter = key;
        this._render();
      });
      return [key, tab];
    });
    this._searchInput = element("input");
    this._searchInput.type = "search";
    this._searchInput.placeholder = "Name, IP oder Version";
    this._searchInput.setAttribute("aria-label", "Ziele suchen");
    this._searchInput.addEventListener("input", () => {
      this._search = this._searchInput.value.trim().toLowerCase();
      this._renderCards();
    });
    toolbar.append(...this._tabs.map(([, tab]) => tab), this._searchInput);
    this._sections = element("div");
    wrap.append(header, this._notice, this._jobView, toolbar, this._sections);
    this.shadowRoot.append(style, wrap);
  }

  _schedule(delay) {
    if (!this.isConnected || !this._hass) return;
    clearTimeout(this._timer);
    this._timer = setTimeout(() => {
      this._timer = null;
      void this._poll();
    }, delay);
  }

  _call(type, fields = {}) {
    return this._hass.callWS({type: `proxmox_updates/${type}`, ...fields});
  }

  _applyNodes(nodes) {
    this._nodes = nodes;
    if (!nodes.some(({entry_id}) => entry_id === this._selectedEntry)) {
      this._selectedEntry = nodes[0]?.entry_id ?? null;
    }
  }

  async _poll() {
    if (!this.isConnected || this._polling) return;
    this._polling = true;
    const epoch = this._epoch;
    const activeJobs = [...this._jobs].filter(([, job]) => job.id && jobActive(job));
    let completed = false;
    try {
      const requests = [
        Promise.resolve().then(() => this._call("status")),
        ...activeJobs.map(([entry_id, job]) =>
          Promise.resolve().then(() => this._call("job", {entry_id, job_id: job.id})),
        ),
      ];
      const [status, ...results] = await Promise.allSettled(requests);
      if (epoch !== this._epoch) return;
      if (status.status === "fulfilled" && Array.isArray(status.value?.nodes)) {
        this._applyNodes(status.value.nodes);
        const entries = new Set(this._nodes.map(({entry_id}) => entry_id));
        for (const entryId of this._jobs.keys()) {
          if (!entries.has(entryId)) this._jobs.delete(entryId);
        }
        for (const entryId of this._maintenanceSelections.keys()) {
          if (!entries.has(entryId)) this._maintenanceSelections.delete(entryId);
        }
        for (const {entry_id, online, status} of this._nodes) {
          const id = status?.active_job;
          const job = this._jobs.get(entry_id);
          if (online && typeof id === "string" && id && job?.id !== id && !jobActive(job)) {
            this._jobs.set(entry_id, {id, label: "Wartungsauftrag", state: "retrieving"});
          }
        }
        this._connectionError = "";
      } else {
        this._applyNodes(this._nodes.map((node) => ({...node, online: false})));
        this._connectionError = "Der Knotenstatus konnte nicht abgerufen werden.";
      }
      activeJobs.forEach(([entryId, job], index) => {
        if (this._jobs.get(entryId) !== job) return;
        const result = results[index];
        if (result.status === "fulfilled" && result.value?.id === job.id && Object.hasOwn(JOB_LABELS, result.value.state)) {
          this._jobs.set(entryId, {...job, ...result.value, pollError: ""});
          if (!jobActive(result.value)) completed = true;
        } else if (result.reason?.code === "not_found") {
          this._jobs.set(entryId, {
            ...job, state: "unknown", pollError: "Der Agent kennt diesen Auftrag nicht mehr.",
          });
        } else {
          this._jobs.set(entryId, {...job, pollError: "Auftragsstatus derzeit nicht abrufbar."});
        }
      });
      this._render();
    } finally {
      if (epoch === this._epoch) {
        this._polling = false;
        const busy = this._nodes.some(({online, status}) => online &&
          (status?.checking || status?.updating || status?.active_job)) ||
          [...this._jobs.values()].some(jobActive);
        this._schedule(completed ? 0 : busy ? POLL_ACTIVE_MS : POLL_IDLE_MS);
      }
    }
  }

  _node() {
    return this._nodes.find(({entry_id}) => entry_id === this._selectedEntry);
  }

  _canMaintain(node) {
    return node?.online && node.status?.capabilities?.maintenance === true;
  }

  _nodeBusy(node) {
    return node?.status?.checking || node?.status?.updating || node?.status?.active_job ||
      jobActive(this._jobs.get(node?.entry_id));
  }

  _selectedTargets(node) {
    const selection = this._maintenanceSelections.get(node?.entry_id);
    return selection && selection.generation === node?.status?.inventory_generation ? selection.targets : [];
  }

  _toggleTarget(node, target) {
    const selected = this._selectedTargets(node);
    let targets;
    if (selected.includes(target)) targets = selected.filter((item) => item !== target);
    else if (target === "host") targets = [target];
    else targets = [...selected.filter((item) => item !== "host"), target];
    if (targets.length > MAX_MAINTENANCE_TARGETS) return;
    this._maintenanceSelections.set(node.entry_id, {generation: node.status.inventory_generation, targets});
    this._render();
  }

  async _start(entryId, action, target, label, {confirmation, expectedTargets, inventoryGeneration, checkpointId} = {}) {
    const node = this._nodes.find(({entry_id}) => entry_id === entryId);
    if (!this._canMaintain(node) || this._nodeBusy(node)) return;
    if (confirmation && !window.confirm(confirmation)) return;
    const pending = {action, target, label, inventoryGeneration, state: "sending"};
    this._jobs.set(entryId, pending);
    this._render();
    try {
      const fields = {entry_id: entryId, action};
      if (target) fields.target = target;
      if (expectedTargets) fields.expected_targets = expectedTargets;
      if (inventoryGeneration) fields.inventory_generation = inventoryGeneration;
      if (checkpointId) fields.checkpoint_id = checkpointId;
      const response = await this._call("action", fields);
      if (typeof response?.job_id !== "string" || !response.job_id) throw new Error();
      this._jobs.set(entryId, {...pending, id: response.job_id, state: "queued"});
    } catch (error) {
      this._jobs.set(entryId, {
        ...pending,
        state: "failed",
        error: typeof error?.message === "string" && error.message ?
          error.message : "Der Wartungsauftrag konnte nicht bestätigt werden.",
      });
    }
    if (this.isConnected) this._render();
    this._schedule(0);
  }

  _render() {
    const node = this._node();
    const status = node?.status;
    const targets = targetList(status);
    const choices = this._nodes.map(({entry_id, status, title}) => [entry_id, status?.node_name || title || entry_id]);
    const choicesKey = JSON.stringify(choices);
    if (choicesKey !== this._choicesKey) {
      this._choicesKey = choicesKey;
      this._selector.replaceChildren(...choices.map(([value, name]) => {
        const option = element("option", name);
        option.value = value;
        return option;
      }));
    }
    this._selector.value = this._selectedEntry ?? "";
    this._selector.disabled = choices.length === 0;
    this._meta.textContent = status ?
      `Letzte Prüfung: ${formatDate(status.last_check)} · Jüngstes Gast-Backup: ${backupAge(status.backup_age_days)}` : "";
    this._notice.textContent = this._connectionError || status?.last_error || "";
    this._notice.hidden = !this._notice.textContent;

    this._renderActions(node, targets);
    this._renderJob(node);
    this._renderCards(node, targets);
  }

  _renderActions(node, targets) {
    const status = node?.status;
    const state = nodeState(node, targets);
    const actionable = targets.filter(({info}) => status.last_check && !status.stale && info.available === true &&
      info.stale === false && !info.error && info.update_available === true && info.can_update === true);
    const canMaintain = this._canMaintain(node);
    const busy = Boolean(this._nodeBusy(node));
    const canPlan = status?.capabilities?.maintenance_plan === true;
    const canBatch = actionable.length > 0 && !canPlan && status?.capabilities?.bulk_update !== false;
    const selectedTargets = this._selectedTargets(node);
    const plannedTargets = actionable.filter(({id}) => selectedTargets.includes(id));
    const key = JSON.stringify([node?.entry_id, node?.online, state, status?.inventory_generation, status?.host?.reboot_required,
      Boolean(status), canMaintain, busy, canBatch, canPlan, selectedTargets, actionable.map(({id, name}) => [id, name])]);
    if (key === this._actionsKey) return;
    this._actionsKey = key;
    const actions = [badge(...state)];
    if (status?.host?.reboot_required) actions.push(badge("Host-Neustart nötig", "notice"));
    if (canMaintain) {
      const {entry_id: entryId} = node;
      const check = button("Jetzt prüfen", () => this._start(entryId, "check", null, "Update-Prüfung"));
      check.disabled = busy;
      actions.push(check);
      if (canPlan) {
        const plan = button(`Wartung planen (${plannedTargets.length})`, () =>
          this._start(entryId, "plan", null, "Wartungsplan", {
            expectedTargets: plannedTargets.map(({id}) => id), inventoryGeneration: status.inventory_generation,
          }), true);
        plan.disabled = busy || !plannedTargets.length;
        actions.push(plan);
      }
      if (canBatch) {
        const updateAll = button(`Alle freigegebenen Updates (${actionable.length})`, () => {
          const names = actionable.map(({name}) => name).join(", ");
          return this._start(entryId, "update", "all", "Sammelupdate", {
            confirmation: `Freigegebene Ziele auf diesem Knoten aktualisieren? ${names}`,
            expectedTargets: actionable.map(({id}) => id),
            inventoryGeneration: status.inventory_generation,
          });
        }, true);
        updateAll.disabled = busy;
        actions.push(updateAll);
      }
    } else if (node?.online && status) {
      actions.push(badge("Nur Lesen"));
    }
    this._headerActions.replaceChildren(...actions);
  }

  _renderJob(node) {
    const job = this._jobs.get(node?.entry_id);
    const status = node?.status;
    const key = JSON.stringify([node?.entry_id, node?.online, job, status?.inventory_generation,
      this._canMaintain(node), Boolean(this._nodeBusy(node)), status?.checking, status?.updating,
      status?.progress, status?.progress_text]);
    if (this._jobKey === key) return;
    this._jobKey = key;
    this._jobView.replaceChildren();
    if (!job && !status?.checking && !status?.updating) return;
    const box = element("section", undefined, "job");
    if (job) {
      const state = JOB_LABELS[job.state];
      const label = [ACTION_LABELS[job.action], job.label, state].filter((part, index, list) =>
        part && part !== list[index - 1]).join(" · ");
      box.append(element("strong", label, job.state === "failed" ? "error" : undefined));
      if (job.detail) box.append(element("p", job.detail, "sub"));
      if (job.error || job.pollError) box.append(element("p", job.error || job.pollError, "error"));
      if (jobActive(job) && !["sending", "retrieving"].includes(job.state)) {
        box.append(progressBar(job.progress, state));
      }
      if (job.result && typeof job.result === "object") {
        const details = element("details");
        details.open = job.action === "preview" || job.action === "plan";
        details.append(element("summary", "Auftragsdetails"), element("pre", JSON.stringify(job.result, null, 2)));
        box.append(details);
      }
      if (job.action === "plan" && job.state === "succeeded") {
        const {targets, cluster, plan_id: planId, inventory_generation: generation, executable} = job.result || {};
        const reviewedGeneration = generation || job.inventoryGeneration;
        const names = Array.isArray(targets) ? targets.map(({name, target}) =>
          name && name !== target ? `${name} (${target})` : target).join(", ") : "";
        if (names) box.append(element("p", `Geprüfte Ziele: ${names}`, "sub"));
        if (Array.isArray(cluster?.blockers) && cluster.blockers.length) {
          const blockers = element("ul", undefined, "notice");
          blockers.append(...cluster.blockers.map((reason) => element("li", reason)));
          box.append(blockers);
        }
        if (planId && executable === true && reviewedGeneration === status?.inventory_generation && this._canMaintain(node)) {
          const execute = button("Wartungsplan ausführen", () => this._start(node.entry_id, "execute-plan", planId,
            "Geplante Wartung", {confirmation: `Wartungsplan für ${names || "die geprüften Ziele"} jetzt ausführen?`,
              inventoryGeneration: reviewedGeneration}), true);
          execute.disabled = Boolean(this._nodeBusy(node));
          box.append(execute);
        } else {
          box.append(element("p", "Der Wartungsplan ist gesperrt oder muss neu erstellt werden.", "notice"));
        }
      }
    } else if (node?.online) {
      const phase = status.progress_text || (status.checking ? "Prüfung läuft" : "Wartungsauftrag läuft");
      box.append(element("strong", phase), progressBar(status.progress, phase));
    }
    if (box.childElementCount) this._jobView.append(box);
  }

  _renderCards(node = this._node(), targets = targetList(node?.status)) {
    const key = JSON.stringify([node?.entry_id, node?.online, node?.status?.last_check,
      node?.status?.inventory_generation, node?.status?.stale,
      node?.status?.capabilities?.maintenance_plan, this._selectedTargets(node),
      this._canMaintain(node), Boolean(this._nodeBusy(node)), this._filter, this._search, targets]);
    if (key === this._cardsKey) return;
    this._cardsKey = key;
    const checked = Boolean(node?.status?.last_check && !node.status.stale);
    const updateCount = node?.online && checked ?
      targets.filter(({info}) => info.available && !info.stale && !info.error && info.update_available).length : 0;
    this._tabs.forEach(([filter, tab]) => {
      tab.setAttribute("aria-pressed", String(this._filter === filter));
      if (filter === "updates") tab.textContent = `Updates (${updateCount})`;
    });
    const filtered = targets.filter(({kind, id, name, info}) => {
      if (this._filter === "updates" && !info.update_available) return false;
      if (!["all", "updates", kind].includes(this._filter)) return false;
      const haystack = [
        id, name, info.ip, info.os, info.dir, info.installed_version, info.latest_version,
      ].join(" ").toLowerCase();
      return haystack.includes(this._search);
    });
    const sections = [];
    for (const [kind, label] of TARGET_GROUPS) {
      const entries = filtered.filter((entry) => entry.kind === kind);
      if (!entries.length) continue;
      const section = element("section");
      const grid = element("div", undefined, "grid");
      grid.append(...entries.map((entry) => this._card(node, entry, checked)));
      section.append(element("h2", label), grid);
      sections.push(section);
    }
    this._sections.replaceChildren(...(sections.length ? sections : [
      element("p", targets.length ? "Keine passenden Ziele." : "Keine Ziele verfügbar.", "empty"),
    ]));
  }

  _card(node, {kind, id, name, info}, checked) {
    const [statusText, variant] = targetState(info, node?.online, checked);
    const card = element("article", undefined, variant === "notice" ? "card has-update" : "card");
    const head = element("div", undefined, "card-head");
    const titles = element("div");
    titles.append(element("h3", name));
    const subtitle = info.dir || (info.uptime ? `Laufzeit ${info.uptime}` : null);
    if (subtitle) titles.append(element("p", subtitle, "sub"));
    head.append(titles, badge(statusText, variant));
    card.append(head);
    if (info.error || info.reason) {
      card.append(element("p", info.error || info.reason, info.error ? "error sub" : "sub"));
    }

    const versions = [info.installed_version, info.update_available ? info.latest_version : null]
      .filter((version, index, list) => version && version !== list[index - 1]);
    const imageCount = Array.isArray(info.images) ? `${info.images.length} Images` : null;
    const containers = Number.isInteger(info.containers_total) ?
      `${info.containers_running ?? 0}/${info.containers_total} Container laufen` : imageCount;
    const facts = [
      info.os, info.ip, info.pve_version, info.kernel && `Kernel ${info.kernel}`,
      info.cpu_temp != null ? `${info.cpu_temp} °C` : null, info.load && `Last ${info.load}`,
      versions.length ? versions.join(" → ") : null, containers,
      info.reboot_required ? "Neustart nötig" : null,
      kind === "docker" && info.approved === false ? "Freigabe erforderlich" : null,
      kind === "host" ? null : `${info.pbs_backup ? "Lokales Backup" : "Backup"}: ${backupAge(info.backup_age_days, info.backup_state)}`,
      pbsBackupLabel(info.pbs_backup),
    ].filter(Boolean);
    if (facts.length) {
      const pills = element("div", undefined, "pills");
      pills.append(...facts.map((fact) => element("span", fact, "pill")));
      card.append(pills);
    }
    const backup = info.pbs_backup;
    if (backup?.detail) card.append(element("p", backup.detail, "sub"));
    if (backup?.identity || backup?.storage_identity || backup?.snapshot) {
      const details = element("details");
      const fields = [
        backup.identity && `Gast-ID: ${backup.identity}`,
        backup.storage_identity && `Speicher-ID: ${backup.storage_identity}`,
        backup.snapshot && `Snapshot: ${backup.snapshot}`,
      ];
      details.append(element("summary", "PBS-Nachweis"), element("pre", fields.filter(Boolean).join("\n")));
      card.append(details);
    }
    for (const metric of [meter("Speicherplatz", info.disk_pct, info.disk_text), meter("RAM", info.ram_pct, info.ram_text)]) {
      if (metric) card.append(metric);
    }
    const notes = info.changelog || info.release_summary;
    if (info.update_available && notes) {
      const details = element("details");
      details.append(element("summary", "Änderungen"), element("pre", notes));
      card.append(details);
    }

    const actions = element("div", undefined, "actions");
    if (this._canMaintain(node) && checked && info.available === true && info.stale === false && !info.error) {
      const {entry_id: entryId} = node;
      const inventoryGeneration = node.status.inventory_generation;
      const busy = this._nodeBusy(node);
      if (info.update_available && (info.can_preview ?? info.can_update)) {
        const preview = button("Vorschau", () => this._start(entryId, "preview", id, name, {inventoryGeneration}));
        preview.disabled = Boolean(busy);
        actions.append(preview);
      }
      if (info.update_available && info.can_update === true) {
        const canPlan = node.status.capabilities?.maintenance_plan === true;
        if (canPlan) {
          const selected = this._selectedTargets(node).includes(id);
          const select = button(selected ? "Aus Plan entfernen" : "Für Wartung auswählen", () => this._toggleTarget(node, id));
          select.setAttribute("aria-pressed", String(selected));
          select.disabled = Boolean(busy);
          actions.append(select);
        }
        if (kind !== "host" || !canPlan) {
          const update = button("Aktualisieren", () => this._start(entryId, "update", id, name, {
            confirmation: `${name} aktualisieren?`, inventoryGeneration,
          }), true);
          update.disabled = Boolean(busy);
          actions.append(update);
        }
      }
      if (kind !== "host" && info.can_reboot === true) {
        const reboot = button("Neu starten", () => this._start(entryId, "reboot", id, name, {
          confirmation: `${name} wirklich neu starten?`, inventoryGeneration,
        }));
        reboot.disabled = Boolean(busy);
        actions.append(reboot);
      }
    }
    if (kind === "docker" && this._canMaintain(node) && checked && info.rollback?.id) {
      const {id: checkpointId, created_at: createdAt} = info.rollback;
      const rollback = button("Vorherige Images wiederherstellen", () =>
        this._start(node.entry_id, "rollback", id, name, {
          checkpointId, inventoryGeneration: node.status.inventory_generation,
          confirmation: `Vorherige Images für ${name} wiederherstellen (${formatDate(createdAt)})?`,
        }));
      rollback.disabled = Boolean(this._nodeBusy(node));
      actions.append(rollback);
    }
    const releaseUrl = safeReleaseUrl(info.release_url);
    if (releaseUrl) {
      const link = element("a", "Release", "link");
      link.href = releaseUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      actions.append(link);
    }
    if (actions.childElementCount) card.append(actions);
    return card;
  }
}

customElements.define("proxmox-updates-panel", ProxmoxUpdatesPanel);
