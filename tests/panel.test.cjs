const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(
  path.join(__dirname, "../custom_components/proxmox_updates/frontend/proxmox-updates-panel.js"),
  "utf8",
);

class Element {
  constructor(tagName) {
    this.tagName = tagName;
    this.children = [];
    this.attributes = new Map();
    this.handlers = new Map();
    this.value = "";
  }

  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes.set(name, value); }
  addEventListener(name, callback) { this.handlers.set(name, callback); }
  attachShadow() { this.shadowRoot = new Element("shadow"); }
  get childElementCount() { return this.children.length; }
  set innerHTML(_) { throw new Error("Panel must use DOM text and attributes"); }
}

function panelFixture(respond, confirmed = true) {
  let Panel;
  let nextTimer = 0;
  let confirmations = 0;
  const timers = new Map();
  const messages = [];
  vm.runInNewContext(source, {
    HTMLElement: Element,
    document: {createElement: (tag) => new Element(tag)},
    customElements: {define: (_tag, implementation) => { Panel = implementation; }},
    window: {confirm: () => { confirmations += 1; return confirmed; }},
    URL,
    setTimeout: (callback, delay) => {
      const id = ++nextTimer;
      timers.set(id, {callback, delay});
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
  });
  const panel = new Panel();
  panel.isConnected = true;
  panel.hass = {
    async callWS(message) {
      messages.push({...message});
      return respond(message);
    },
  };
  return {panel, messages, timers, confirmationCount: () => confirmations};
}

function target(fields = {}) {
  return {
    available: true, stale: false, error: null, updates: 0, update_available: false,
    can_update: false, can_reboot: false, ...fields,
  };
}

function node(entry_id, fields = {}, online = true) {
  return {
    entry_id, online, title: `Agent ${entry_id}`,
    status: {
      api_version: 2, agent_id: entry_id, node_name: entry_id, capabilities: {maintenance: true},
      inventory_generation: `inventory-for-${entry_id}`,
      last_check: "2026-12-26T17:00:00Z", host: target(), lxcs: {}, vms: {}, docker: {},
      ...fields,
    },
  };
}

function find(element, predicate) {
  const matches = predicate(element) ? [element] : [];
  return matches.concat(element.children.flatMap((child) => find(child, predicate)));
}

function text(element) {
  return find(element, (item) => typeof item.textContent === "string")
    .map((item) => item.textContent)
    .join(" ");
}

function getButton(element, label) {
  const [match] = find(element, (item) => item.tagName === "button" && item.textContent === label);
  assert.ok(match, `missing button: ${label}`);
  return match;
}

test("displays offline, stale and incomplete checks without a green status", async () => {
  let response = {nodes: [node("pve", {}, false)]};
  const {panel} = panelFixture(() => response);
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Knoten nicht erreichbar/);
  assert.doesNotMatch(text(panel.shadowRoot), /Alles aktuell|Jetzt prüfen/);

  response = {nodes: [node("pve", {host: target({stale: true}), last_check: null})]};
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Prüfung unvollständig|Prüfstand unbekannt oder veraltet/);
  assert.doesNotMatch(text(panel.shadowRoot), /Alles aktuell/);

  response = {nodes: [node("pve")]};
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Alles aktuell/);

  response = {nodes: [node("pve", {stale: true})]};
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Prüfung unvollständig/);
  assert.doesNotMatch(text(panel.shadowRoot), /Alles aktuell/);

  response = {nodes: [node("pve", {last_error: "Prüfung unterbrochen"})]};
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Prüfung unterbrochen/);
  assert.doesNotMatch(text(panel.shadowRoot), /Alles aktuell/);
});

test("renders remote values as text and accepts only HTTPS release links", async () => {
  const name = 'LXC <demo> & "QA"';
  const container = target({name, changelog: "A & B < 2", update_available: true, updates: 2});
  const data = node("pve", {
    capabilities: {maintenance: false},
    host: target({error: "A & B > 3"}),
    lxcs: {100: container},
    docker: {
      demo: target({release_url: "http://example.test/releases"}),
      accepted: target({release_url: "https://example.test/releases"}),
      relative: target({release_url: "/releases"}),
    },
  });
  const {panel} = panelFixture(() => ({nodes: [data]}));
  await panel._poll();
  assert.ok(text(panel.shadowRoot).includes(name));
  assert.ok(text(panel.shadowRoot).includes(container.changelog));
  assert.match(text(panel.shadowRoot), /Nur Lesen/);
  assert.doesNotMatch(text(panel.shadowRoot), /Jetzt prüfen|Alle freigegebenen Updates/);
  const links = find(panel.shadowRoot, (item) => item.tagName === "a");
  assert.deepEqual(links.map((link) => link.href), ["https://example.test/releases"]);
  assert.equal(links[0].rel, "noopener noreferrer");
});

test("distinguishes unsupported and stopped guests from a failed check", async () => {
  const guests = {
    100: target({available: false, inspection_state: "stopped", reason: "Test-Gast ist aus"}),
    101: target({available: false, inspection_state: "unsupported", reason: "Kompatible APT-Umgebung fehlt"}),
  };
  let response = {nodes: [node("pve", {lxcs: guests})]};
  const {panel} = panelFixture(() => response);
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Prüfbare Ziele aktuell.*Gestoppt.*Test-Gast ist aus.*Nicht unterstützt/);
  response = {nodes: [node("pve", {lxcs: {...guests, 102: target({
    available: false, inspection_state: "failed", error: "Paketprüfung fehlgeschlagen",
  })}})]};
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Prüfung unvollständig.*Paketprüfung fehlgeschlagen/);
  assert.doesNotMatch(text(panel.shadowRoot), /Ziele aktuell|Alles aktuell/);
});

test("uses the selected entry for actions, tracks the job ID and shows actual progress", async () => {
  let state = "running";
  const update = target({update_available: true, updates: 1, can_update: true});
  const nodes = [node("pve1", {lxcs: {100: update}}), node("pve2", {lxcs: {100: update}})];
  const {panel, messages, confirmationCount, timers} = panelFixture((message) => {
    if (message.type.endsWith("/status")) return {nodes};
    if (message.type.endsWith("/action")) return {job_id: "job-1"};
    return {id: "job-1", action: "update", target: "lxc/100", state, progress: 35, detail: "Paketprüfung"};
  });
  await panel._poll();

  panel._selector.value = "pve2";
  panel._selector.handlers.get("change")();
  await getButton(panel.shadowRoot, "Aktualisieren").handlers.get("click")();
  assert.equal(confirmationCount(), 1);
  assert.deepEqual(messages[1], {
    type: "proxmox_updates/action", entry_id: "pve2", action: "update", target: "lxc/100",
    inventory_generation: "inventory-for-pve2",
  });
  assert.match(text(panel.shadowRoot), /Wartet/);
  const [queued] = find(panel.shadowRoot, (item) => item.tagName === "progress");
  assert.equal(queued.value, "");

  await panel._poll();
  assert.deepEqual(messages[3], {type: "proxmox_updates/job", entry_id: "pve2", job_id: "job-1"});
  assert.match(text(panel.shadowRoot), /Paketprüfung/);
  const [running] = find(panel.shadowRoot, (item) => item.tagName === "progress");
  assert.equal(running.value, 35);

  state = "succeeded";
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Abgeschlossen/);
  assert.equal(find(panel.shadowRoot, (item) => item.tagName === "progress").length, 0);
  assert.equal([...timers.values()][0].delay, 0);
  panel.disconnectedCallback();
  assert.equal(timers.size, 0);
});

test("batch action includes exactly the displayed eligible targets for the selected node", async () => {
  const update = target({update_available: true, updates: 1, can_update: true});
  const nodes = [node("other", {host: update}), node("pve", {
    lxcs: {100: update, 101: {...update, stale: true}},
    docker: {supported: update, unapproved: {...update, can_update: false}},
  })];
  const {panel, messages, confirmationCount} = panelFixture((message) =>
    message.type.endsWith("/status") ? {nodes} : {job_id: "batch"}
  );
  await panel._poll();
  panel._selector.value = "pve";
  panel._selector.handlers.get("change")();
  await getButton(panel.shadowRoot, "Alle freigegebenen Updates (2)").handlers.get("click")();
  assert.equal(confirmationCount(), 1);
  assert.deepEqual(JSON.parse(JSON.stringify(messages[1])), {
    type: "proxmox_updates/action", entry_id: "pve", action: "update", target: "all",
    expected_targets: ["lxc/100", "docker/supported"],
    inventory_generation: "inventory-for-pve",
  });
});

test("a confirmation binds to the displayed inventory even if the same route is reused", async () => {
  const update = target({update_available: true, updates: 1, can_update: true});
  let response = {nodes: [node("pve", {lxcs: {100: {...update, name: "Alt"}}})]};
  const {panel, messages} = panelFixture((message) => {
    if (message.type.endsWith("/status")) return response;
    throw Object.assign(new Error("Das Inventar wurde aktualisiert"), {code: "conflict"});
  });
  await panel._poll();
  const confirmOld = getButton(panel.shadowRoot, "Aktualisieren").handlers.get("click");
  response = {nodes: [node("pve", {
    inventory_generation: "new-inventory", lxcs: {100: {...update, name: "Neu"}},
  })]};
  await panel._poll();
  await confirmOld();
  assert.equal(messages[2].inventory_generation, "inventory-for-pve");
  assert.match(text(panel.shadowRoot), /Das Inventar wurde aktualisiert/);
});

test("shows rejected requests as failures and prevents cancelled batch actions", async () => {
  const nodes = [node("pve", {host: target({update_available: true, updates: 2, can_update: true})})];
  const {panel, messages, confirmationCount} = panelFixture((message) => {
    if (message.type.endsWith("/status")) return {nodes};
    throw new Error("Die Wartungsaktion wurde abgelehnt.");
  }, false);
  await panel._poll();
  await getButton(panel.shadowRoot, "Alle freigegebenen Updates (1)").handlers.get("click")();
  assert.equal(confirmationCount(), 1);
  assert.equal(messages.length, 1);

  await getButton(panel.shadowRoot, "Jetzt prüfen").handlers.get("click")();
  assert.match(text(panel.shadowRoot), /Fehlgeschlagen.*Die Wartungsaktion wurde abgelehnt/);
  assert.equal(find(panel.shadowRoot, (item) => item.tagName === "progress").length, 0);
});

test("follows an existing job after reload and reports a forgotten result as unknown", async () => {
  let active = true;
  const {panel, messages} = panelFixture((message) => {
    if (message.type.endsWith("/status")) {
      return {nodes: [node("pve", {active_job: active ? "existing-job" : null})]};
    }
    throw Object.assign(new Error("Agent job missing"), {code: "not_found"});
  });
  await panel._poll();
  assert.equal(getButton(panel.shadowRoot, "Jetzt prüfen").disabled, true);
  assert.match(text(panel.shadowRoot), /Wird abgerufen/);

  active = false;
  await panel._poll();
  assert.deepEqual(messages[2], {
    type: "proxmox_updates/job", entry_id: "pve", job_id: "existing-job",
  });
  assert.match(text(panel.shadowRoot), /Ergebnis unbekannt/);
  assert.equal(getButton(panel.shadowRoot, "Jetzt prüfen").disabled, false);
});

test("binds a reviewed maintenance plan to selected targets and explicit execution", async () => {
  const update = target({update_available: true, updates: 2, can_update: true});
  const fixture = node("pve", {
    capabilities: {maintenance: true, maintenance_plan: true},
    lxcs: {100: {...update, name: "One"}, 101: {...update, name: "Two"}},
  });
  const {panel, messages, confirmationCount} = panelFixture((message) => {
    if (message.type.endsWith("/status")) return {nodes: [fixture]};
    if (message.type.endsWith("/job")) return {
      id: "job-plan", action: "plan", state: "succeeded", result: {
        plan_id: "approved-plan", executable: true, inventory_generation: "inventory-for-pve",
        targets: [{target: "lxc/101", name: "Two", updates: 2}], cluster: {quorate: true},
      },
    };
    return {job_id: "job-plan"};
  });
  await panel._poll();
  assert.doesNotMatch(text(panel.shadowRoot), /Alle freigegebenen Updates/);
  const [, two] = find(panel.shadowRoot, (item) => item.tagName === "button" &&
    item.textContent === "Für Wartung auswählen");
  two.handlers.get("click")();
  await getButton(panel.shadowRoot, "Wartung planen (1)").handlers.get("click")();
  assert.equal(confirmationCount(), 0);
  assert.deepEqual(JSON.parse(JSON.stringify(messages[1])), {
    type: "proxmox_updates/action", entry_id: "pve", action: "plan",
    expected_targets: ["lxc/101"], inventory_generation: "inventory-for-pve",
  });
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Geprüfte Ziele: Two/);
  await getButton(panel.shadowRoot, "Wartungsplan ausführen").handlers.get("click")();
  assert.equal(confirmationCount(), 1);
  assert.deepEqual(messages.at(-1), {
    type: "proxmox_updates/action", entry_id: "pve", action: "execute-plan",
    target: "approved-plan", inventory_generation: "inventory-for-pve",
  });
});

test("shows separate backup evidence and confirms the displayed rollback checkpoint", async () => {
  const fixture = node("pve", {
    docker: {demo: target({
      available: false, error: "Healthcheck failed",
      backup_age_days: 1, pbs_backup: {
        state: "verified", verified: true, age_days: 2, storage: "pbs-test",
        identity: "guest-evidence", storage_identity: "storage-evidence", snapshot: "pbs-test:backup/ct/100/fixture",
      },
      rollback: {id: "stored-checkpoint", created_at: "2026-12-26T17:00:00Z"},
    })},
  });
  const {panel, messages, confirmationCount} = panelFixture((message) =>
    message.type.endsWith("/status") ? {nodes: [fixture]} : {job_id: "rollback-job"}
  );
  await panel._poll();
  assert.match(text(panel.shadowRoot), /Lokales Backup/);
  assert.match(text(panel.shadowRoot), /PBS: pbs-test.*verifiziert/);
  assert.match(text(panel.shadowRoot), /Gast-ID: guest-evidence.*Speicher-ID: storage-evidence.*Snapshot:/s);
  await getButton(panel.shadowRoot, "Vorherige Images wiederherstellen").handlers.get("click")();
  assert.equal(confirmationCount(), 1);
  assert.deepEqual(messages.at(-1), {
    type: "proxmox_updates/action", entry_id: "pve", action: "rollback",
    target: "docker/demo", inventory_generation: "inventory-for-pve", checkpoint_id: "stored-checkpoint",
  });
});
