class ProxmoxUpdatesPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _val(id, fallback = "–") {
    return this._hass?.states?.[id]?.state ?? fallback;
  }

  _formatDate(iso) {
    if (!iso || iso === "–" || iso === "unknown" || iso === "unavailable") return "–";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString("de-DE", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }) + " Uhr";
  }

  _press(entityId) {
    if (!this._hass) return;
    this._hass.callService("button", "press", { entity_id: entityId });
  }

  _install(entityId) {
    if (!this._hass) return;
    this._hass.callService("update", "install", { entity_id: entityId });
  }

  _pctColor(pct) {
    const n = Number(pct) || 0;
    if (n >= 85) return "#ef4444";
    if (n >= 70) return "#f59e0b";
    return "#22c55e";
  }

  _render() {
    if (!this._hass) return;
    const states = this._hass.states;
    const total = Number(this._val("sensor.proxmox_updates_gesamt", 0)) || 0;
    const updating = this._val("binary_sensor.proxmox_update_lauft", "off") === "on";
    const rebootReq = this._val("binary_sensor.proxmox_neustart_erforderlich", "off") === "on";
    const lastCheck = this._formatDate(this._val("sensor.proxmox_letzte_prufung", "–"));
    const lastResult = this._val("sensor.proxmox_update_status", "idle");
    const backupAge = this._val("sensor.proxmox_backup_alter", "–");
    const hostDisk = Number(this._val("sensor.proxmox_host_disk", 0)) || 0;
    const hostRam = Number(this._val("sensor.proxmox_host_ram", 0)) || 0;

    const lxcUpdates = Object.keys(states)
      .filter((id) => id.startsWith("update.proxmox_lxc_"))
      .sort();
    const dockerUpdates = Object.keys(states)
      .filter((id) => id.startsWith("update.proxmox_docker_"))
      .sort();
    const hostUpdateId = "update.proxmox_host_pve";
    const hostHasUpdate = states[hostUpdateId]?.state === "on";

    const statusBadge = updating
      ? `<span class="badge warn">⏳ Update läuft…</span>`
      : total > 0
      ? `<span class="badge orange">🟠 ${total} Update(s) verfügbar</span>`
      : `<span class="badge ok">🟢 Alles aktuell</span>`;

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          min-height: 100vh;
          background: var(--primary-background-color, #0f172a);
          color: var(--primary-text-color, #f1f5f9);
          font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
          padding: 20px;
          box-sizing: border-box;
        }
        .wrap { max-width: 1200px; margin: 0 auto; }
        .hero {
          background: linear-gradient(135deg, rgba(229,112,0,0.18), rgba(15,23,42,0.92));
          border: 1px solid rgba(229,112,0,0.35);
          border-radius: 20px;
          padding: 24px 28px;
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          justify-content: space-between;
          gap: 16px;
          margin-bottom: 20px;
        }
        .hero h1 { margin: 0 0 6px; font-size: 26px; font-weight: 700; letter-spacing: -0.02em; }
        .meta { font-size: 13px; opacity: 0.78; }
        .badge {
          display: inline-flex;
          align-items: center;
          padding: 6px 14px;
          border-radius: 999px;
          font-weight: 600;
          font-size: 13px;
        }
        .badge.ok { background: rgba(34,197,94,0.18); color: #4ade80; border: 1px solid rgba(34,197,94,0.4); }
        .badge.orange { background: rgba(229,112,0,0.22); color: #fb923c; border: 1px solid rgba(229,112,0,0.5); }
        .badge.warn { background: rgba(245,158,11,0.22); color: #fbbf24; border: 1px solid rgba(245,158,11,0.5); }
        .badge.danger { background: rgba(239,68,68,0.22); color: #f87171; border: 1px solid rgba(239,68,68,0.5); }
        .actions { display: flex; flex-wrap: wrap; gap: 10px; }
        button {
          display: inline-flex;
          align-items: center;
          gap: 7px;
          border: 1px solid rgba(255,255,255,0.12);
          background: rgba(255,255,255,0.06);
          color: inherit;
          padding: 10px 16px;
          border-radius: 12px;
          font-weight: 600;
          font-size: 13px;
          cursor: pointer;
          transition: transform .12s ease, background .15s ease;
        }
        button svg { width: 15px; height: 15px; flex-shrink: 0; }
        button:hover { background: rgba(255,255,255,0.14); transform: translateY(-1px); }
        button.primary { background: #e57000; border-color: #e57000; color: #fff; }
        button.primary:hover { background: #f2851d; }
        button.danger { background: rgba(239,68,68,0.18); border-color: rgba(239,68,68,0.4); color: #fca5a5; }
        .section-title { font-size: 15px; font-weight: 700; text-transform: uppercase; letter-spacing: .06em; opacity: .7; margin: 24px 0 12px; }
        .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 14px; }
        .card {
          background: var(--card-background-color, #1e293b);
          border: 1px solid rgba(255,255,255,0.08);
          border-radius: 16px;
          padding: 16px 18px;
          display: flex;
          flex-direction: column;
          gap: 10px;
        }
        .card.has-update { border-color: rgba(229,112,0,0.6); box-shadow: 0 0 0 1px rgba(229,112,0,0.2); }
        .card-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
        .card-title { font-weight: 700; font-size: 15px; }
        .bar-wrap { font-size: 12px; opacity: 0.85; }
        .bar { height: 7px; border-radius: 999px; background: rgba(255,255,255,0.08); overflow: hidden; margin-top: 4px; }
        .bar > div { height: 100%; border-radius: 999px; transition: width .3s ease; }
        .card-foot { display: flex; justify-content: space-between; align-items: center; margin-top: auto; gap: 8px; }
      </style>

      <div class="wrap">
        <div class="hero">
          <div>
            <h1>Proxmox Center</h1>
            <div style="margin-bottom:8px;">
              ${statusBadge}
              ${rebootReq ? `<span class="badge danger" style="margin-left:8px;">Neustart erforderlich</span>` : ""}
            </div>
            <div class="meta">Letzte Prüfung: ${lastCheck} · Status: ${lastResult} · Backup-Alter: ${backupAge} Tage</div>
          </div>
          <div class="actions">
            <button data-btn="button.proxmox_updates_jetzt_prufen">↻ Jetzt prüfen</button>
            <button class="primary" data-btn="button.proxmox_alle_aktualisieren">⬆ Alle aktualisieren</button>
            <button class="danger" data-btn="button.proxmox_host_neustart">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>
              Host Neustart
            </button>
          </div>
        </div>

        <div class="section-title">Proxmox Host (PVE)</div>
        <div class="grid">
          <div class="card ${hostHasUpdate ? "has-update" : ""}">
            <div class="card-head">
              <div class="card-title">PVE Host</div>
              <span class="badge ${hostHasUpdate ? "orange" : "ok"}">${hostHasUpdate ? states[hostUpdateId]?.attributes?.latest_version || "Update" : "Aktuell"}</span>
            </div>
            <div class="bar-wrap">Disk: ${hostDisk}%<div class="bar"><div style="width:${hostDisk}%;background:${this._pctColor(hostDisk)}"></div></div></div>
            <div class="bar-wrap">RAM: ${hostRam}%<div class="bar"><div style="width:${hostRam}%;background:${this._pctColor(hostRam)}"></div></div></div>
            <div class="card-foot">
              <button data-install="${hostUpdateId}" class="${hostHasUpdate ? "primary" : ""}">${hostHasUpdate ? "Installieren" : "Prüfen"}</button>
            </div>
          </div>
        </div>

        <div class="section-title">LXC Container (${lxcUpdates.length})</div>
        <div class="grid">
          ${lxcUpdates.map((id) => {
            const st = states[id];
            const isOn = st.state === "on";
            const name = st.attributes.friendly_name?.replace("Proxmox LXC ", "") || id;
            const latest = st.attributes.latest_version || "aktuell";
            const m = id.match(/lxc_(\d+)_/);
            const vmid = m ? m[1] : "";
            const disk = Number(this._val(`sensor.proxmox_lxc_${vmid}_disk`, 0)) || 0;
            const ram = Number(this._val(`sensor.proxmox_lxc_${vmid}_ram`, 0)) || 0;
            const hasMetrics = states[`sensor.proxmox_lxc_${vmid}_disk`] !== undefined;
            return `
              <div class="card ${isOn ? "has-update" : ""}">
                <div class="card-head">
                  <div class="card-title">${name}</div>
                  <span class="badge ${isOn ? "orange" : "ok"}">${isOn ? latest : "Aktuell"}</span>
                </div>
                ${hasMetrics ? `
                  <div class="bar-wrap">Disk: ${disk}%<div class="bar"><div style="width:${disk}%;background:${this._pctColor(disk)}"></div></div></div>
                  <div class="bar-wrap">RAM: ${ram}%<div class="bar"><div style="width:${ram}%;background:${this._pctColor(ram)}"></div></div></div>
                ` : ""}
                <div class="card-foot">
                  <button data-install="${id}" class="${isOn ? "primary" : ""}">${isOn ? "Aktualisieren" : "Installieren"}</button>
                  <button data-btn="button.proxmox_lxc_${vmid}_neustart">Neustart</button>
                </div>
              </div>
            `;
          }).join("")}
        </div>

        <div class="section-title">Docker-Compose Stacks (${dockerUpdates.length})</div>
        <div class="grid">
          ${dockerUpdates.map((id) => {
            const st = states[id];
            const isOn = st.state === "on";
            const name = st.attributes.friendly_name?.replace("Proxmox Docker ", "") || id;
            const latest = st.attributes.latest_version || "aktuell";
            return `
              <div class="card ${isOn ? "has-update" : ""}">
                <div class="card-head">
                  <div class="card-title">${name}</div>
                  <span class="badge ${isOn ? "orange" : "ok"}">${isOn ? latest : "Aktuell"}</span>
                </div>
                <div class="card-foot">
                  <button data-install="${id}" class="${isOn ? "primary" : ""}">${isOn ? "Image aktualisieren" : "Pull / Update"}</button>
                </div>
              </div>
            `;
          }).join("")}
        </div>
      </div>
    `;

    this.shadowRoot.querySelectorAll("button[data-btn]").forEach((btn) => {
      btn.addEventListener("click", () => this._press(btn.dataset.btn));
    });
    this.shadowRoot.querySelectorAll("button[data-install]").forEach((btn) => {
      btn.addEventListener("click", () => this._install(btn.dataset.install));
    });
  }
}

customElements.define("proxmox-updates-panel", ProxmoxUpdatesPanel);
