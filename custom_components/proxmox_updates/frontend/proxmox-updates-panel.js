class ProxmoxUpdatesPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._filter = "all";
    this._search = "";
    this._toast = "";
    this._toastTimer = null;
    this._busy = {}; // entityId -> { label, ts }
  }

  set hass(hass) {
    this._hass = hass;
    const now = Date.now();
    const checking = hass?.states?.["binary_sensor.proxmox_prufung_lauft"]?.state === "on";
    const updating = hass?.states?.["binary_sensor.proxmox_update_lauft"]?.state === "on";
    for (const [key, info] of Object.entries(this._busy)) {
      const age = now - info.ts;
      if (age > 15000 && !checking && !updating) {
        delete this._busy[key];
      } else if (key.startsWith("update.") && hass?.states?.[key]?.state === "off" && age > 4000) {
        delete this._busy[key];
      }
    }
    this._render();
  }

  _val(id, fallback = "–") {
    const s = this._hass?.states?.[id]?.state;
    if (s === undefined || s === null || s === "unknown" || s === "unavailable") return fallback;
    return s;
  }

  _formatDate(iso) {
    if (!iso || iso === "–") return "–";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return (
      d.toLocaleString("de-DE", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }) + " Uhr"
    );
  }

  _showToast(msg) {
    this._toast = msg;
    clearTimeout(this._toastTimer);
    this._render();
    this._toastTimer = setTimeout(() => {
      this._toast = "";
      this._render();
    }, 3500);
  }

  _setBusy(key, label) {
    this._busy[key] = { label, ts: Date.now() };
    this._render();
  }

  _press(entityId, label, confirmMsg = null) {
    if (!this._hass || this._busy[entityId]) return;
    if (confirmMsg && !window.confirm(confirmMsg)) return;
    this._setBusy(entityId, label);
    this._hass.callService("button", "press", { entity_id: entityId });
    this._showToast(`${label} gestartet…`);
  }

  _install(entityId, label) {
    if (!this._hass || this._busy[entityId]) return;
    this._setBusy(entityId, label);
    this._hass.callService("update", "install", { entity_id: entityId });
    this._showToast(`Update für ${label} gestartet…`);
  }

  _pctColor(pct) {
    const n = Number(pct) || 0;
    if (n >= 85) return "#ef4444";
    if (n >= 70) return "#f59e0b";
    return "#22c55e";
  }

  _renderBar(label, val, subText = "") {
    const hasVal = val !== "–" && val !== "" && !Number.isNaN(Number(val));
    const n = hasVal ? Math.min(100, Math.max(0, Number(val))) : 0;
    const display = hasVal ? (subText ? `${subText} (${n}%)` : `${n}%`) : "–";
    const color = hasVal ? this._pctColor(n) : "rgba(255,255,255,0.18)";
    return `
      <div class="bar-wrap">
        <div class="bar-label"><span>${label}</span><span>${display}</span></div>
        <div class="bar"><div style="width:${n}%;background:${color}"></div></div>
      </div>
    `;
  }

  _render() {
    if (!this._hass) return;
    const states = this._hass.states;
    const total = Number(this._val("sensor.proxmox_updates_gesamt", 0)) || 0;
    const updating = this._val("binary_sensor.proxmox_update_lauft", "off") === "on";
    const checking = this._val("binary_sensor.proxmox_prufung_lauft", "off") === "on";
    const rebootReq = this._val("binary_sensor.proxmox_neustart_erforderlich", "off") === "on";
    const lastCheck = this._formatDate(this._val("sensor.proxmox_letzte_prufung", "–"));
    const lastResult = this._val("sensor.proxmox_update_status", "idle");
    const lastError = this._val("sensor.proxmox_letzter_fehler", "");
    const backupAge = this._val("sensor.proxmox_backup_alter", "–");
    const progressPct = Number(this._val("sensor.proxmox_fortschritt", 0)) || 0;
    const progressText = this._val("sensor.proxmox_fortschritt_text", "");
    const hostDisk = this._val("sensor.proxmox_host_disk", "–");
    const hostRam = this._val("sensor.proxmox_host_ram", "–");

    const hostUpdateId = "update.proxmox_host_pve";
    const hostSt = states[hostUpdateId];
    const hostAttrs = hostSt?.attributes || {};
    const hostHasUpdate = hostSt?.state === "on";

    const q = this._search.trim().toLowerCase();
    const matchesSearch = (text) => !q || text.toLowerCase().includes(q);

    const lxcUpdates = Object.keys(states).filter((id) => /^update\.proxmox_lxc_\d+_/.test(id)).sort();
    const vmUpdates = Object.keys(states).filter((id) => /^update\.proxmox_vm_\d+_/.test(id)).sort();
    const dockerUpdates = Object.keys(states).filter((id) => id.startsWith("update.proxmox_docker_")).sort();

    const anyBusy = checking || updating || Object.keys(this._busy).length > 0;
    const statusBadge = updating
      ? `<span class="badge warn"><span class="dot pulse"></span>Update läuft…</span>`
      : checking
      ? `<span class="badge info"><span class="dot pulse"></span>Prüfung läuft…</span>`
      : total > 0
      ? `<span class="badge orange"><span class="dot"></span>${total} Update(s) verfügbar</span>`
      : `<span class="badge ok"><span class="dot"></span>Alles aktuell</span>`;

    const showHost =
      (this._filter === "all" || (this._filter === "updates" && hostHasUpdate)) &&
      matchesSearch(`pve host ${hostAttrs.pve_version || ""} ${hostAttrs.kernel || ""}`);

    const filteredLxcs = lxcUpdates.filter((id) => {
      if (this._filter !== "all" && this._filter !== "lxc" && this._filter !== "updates") return false;
      const st = states[id];
      if (this._filter === "updates" && st?.state !== "on") return false;
      const a = st?.attributes || {};
      return matchesSearch(`${id} ${a.friendly_name || ""} ${a.ip || ""} ${a.os || ""}`);
    });

    const filteredVms = vmUpdates.filter((id) => {
      if (this._filter !== "all" && this._filter !== "vm" && this._filter !== "updates") return false;
      const st = states[id];
      if (this._filter === "updates" && st?.state !== "on") return false;
      const a = st?.attributes || {};
      return matchesSearch(`${id} ${a.friendly_name || ""} ${a.ip || ""} ${a.os || ""}`);
    });

    const filteredDockers = dockerUpdates.filter((id) => {
      if (this._filter !== "all" && this._filter !== "docker" && this._filter !== "updates") return false;
      const st = states[id];
      if (this._filter === "updates" && st?.state !== "on") return false;
      const a = st?.attributes || {};
      return matchesSearch(`${id} ${a.friendly_name || ""} ${a.installed_version || ""} ${a.dir || ""}`);
    });

    const icons = {
      refresh: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>`,
      update: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5"/><polyline points="5 12 12 5 19 12"/></svg>`,
      power: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>`,
      server: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="7" rx="2"/><rect x="2" y="14" width="20" height="7" rx="2"/><line x1="6" y1="6.5" x2="6.01" y2="6.5"/><line x1="6" y1="17.5" x2="6.01" y2="17.5"/></svg>`,
      restart: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>`,
      ext: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>`,
      spin: `<span class="spinner"></span>`,
    };

    const focusedInput = this.shadowRoot.activeElement?.id === "search-input";
    const selStart = focusedInput ? this.shadowRoot.activeElement.selectionStart : null;

    const checkBusy = checking || Boolean(this._busy["button.proxmox_updates_jetzt_prufen"]);
    const allBusy = updating || Boolean(this._busy["button.proxmox_alle_aktualisieren"]);
    const hostRebootBusy = Boolean(this._busy["button.proxmox_host_neustart"]);
    const liveProgressLabel = progressText && progressText !== "–" ? progressText : (updating ? `Update läuft (${lastResult})…` : "Prüfe Systeme…");
    const liveProgressPct = progressPct > 0 ? progressPct : 25;

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block; min-height: 100vh;
          background: var(--primary-background-color, #0b1120);
          color: var(--primary-text-color, #f1f5f9);
          font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
          padding: 18px 20px 54px; box-sizing: border-box;
        }
        .wrap { max-width: 1280px; margin: 0 auto; }
        .hero {
          background: linear-gradient(135deg, rgba(229,112,0,0.20) 0%, rgba(15,23,42,0.92) 65%);
          border: 1px solid rgba(229,112,0,0.35);
          border-radius: 22px; padding: 24px 26px;
          display: flex; flex-direction: column; gap: 16px;
          margin-bottom: 18px; box-shadow: 0 12px 32px rgba(0,0,0,0.22);
        }
        .hero-top { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 16px; }
        .brand { display: flex; align-items: center; gap: 12px; }
        .brand-icon {
          width: 44px; height: 44px; border-radius: 13px;
          background: linear-gradient(135deg, #e57000, #f59e0b);
          display: flex; align-items: center; justify-content: center;
          color: #fff; box-shadow: 0 6px 16px rgba(229,112,0,0.35);
        }
        .brand-icon svg { width: 24px; height: 24px; }
        .hero h1 { margin: 0; font-size: 24px; font-weight: 800; letter-spacing: -0.02em; }
        .meta { font-size: 12.5px; opacity: 0.78; margin-top: 3px; }
        .live-progress {
          background: rgba(15,23,42,0.65); border: 1px solid rgba(229,112,0,0.4);
          border-radius: 14px; padding: 12px 14px;
        }
        .live-progress-head { display: flex; justify-content: space-between; font-size: 12.5px; font-weight: 600; margin-bottom: 7px; }
        .pbar { height: 8px; border-radius: 999px; background: rgba(255,255,255,0.1); overflow: hidden; }
        .pbar > div {
          height: 100%; border-radius: 999px;
          background: linear-gradient(90deg, #e57000, #fbbf24, #e57000);
          background-size: 200% 100%;
          animation: shimmer 1.6s linear infinite;
          transition: width .35s ease;
        }
        @keyframes shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
        .spinner {
          width: 13px; height: 13px; border-radius: 50%;
          border: 2px solid rgba(255,255,255,0.28); border-top-color: currentColor;
          animation: spin .75s linear infinite; display: inline-block;
        }
        @keyframes spin { to { transform: rotate(360deg); } }
        .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
        .kpi { background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.07); border-radius: 14px; padding: 11px 14px; }
        .kpi-label { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; opacity: .65; }
        .kpi-val { font-size: 18px; font-weight: 800; margin-top: 4px; }
        .badge { display: inline-flex; align-items: center; gap: 6px; padding: 4px 11px; border-radius: 999px; font-weight: 600; font-size: 12px; white-space: nowrap; }
        .pill { display: inline-flex; align-items: center; gap: 4px; padding: 3px 8px; border-radius: 7px; font-size: 11.5px; font-weight: 600; background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.09); }
        .pill.ver { color: #38bdf8; border-color: rgba(56,189,248,0.3); background: rgba(56,189,248,0.1); }
        .pill.warn { color: #fca5a5; border-color: rgba(239,68,68,0.4); background: rgba(239,68,68,0.16); }
        .pills { display: flex; flex-wrap: wrap; gap: 6px; }
        .dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
        .dot.pulse { animation: pulse 1.2s infinite; }
        @keyframes pulse { 0%,100% { opacity: 1; transform: scale(1); } 50% { opacity: .4; transform: scale(.8); } }
        .badge.ok { background: rgba(34,197,94,0.16); color: #4ade80; border: 1px solid rgba(34,197,94,0.38); }
        .badge.info { background: rgba(56,189,248,0.16); color: #38bdf8; border: 1px solid rgba(56,189,248,0.4); }
        .badge.orange { background: rgba(229,112,0,0.22); color: #fb923c; border: 1px solid rgba(229,112,0,0.5); }
        .badge.warn { background: rgba(245,158,11,0.22); color: #fbbf24; border: 1px solid rgba(245,158,11,0.5); }
        .badge.danger { background: rgba(239,68,68,0.22); color: #f87171; border: 1px solid rgba(239,68,68,0.5); }
        .actions { display: flex; flex-wrap: wrap; gap: 8px; }
        button, a.btn {
          display: inline-flex; align-items: center; gap: 6px; text-decoration: none;
          border: 1px solid rgba(255,255,255,0.12); background: rgba(255,255,255,0.06);
          color: inherit; padding: 9px 14px; border-radius: 11px;
          font-weight: 600; font-size: 13px; cursor: pointer;
          transition: transform .12s ease, background .15s ease, opacity .15s ease;
        }
        button:disabled { opacity: 0.65; cursor: wait; transform: none; }
        button svg, a.btn svg { width: 14px; height: 14px; flex-shrink: 0; }
        button:hover:not(:disabled), a.btn:hover { background: rgba(255,255,255,0.14); transform: translateY(-1px); }
        button.primary { background: #e57000; border-color: #e57000; color: #fff; }
        button.primary:hover:not(:disabled) { background: #f2851d; }
        button.danger { background: rgba(239,68,68,0.16); border-color: rgba(239,68,68,0.4); color: #fca5a5; }
        button.sm, a.btn.sm { padding: 6px 10px; font-size: 12px; border-radius: 9px; }
        .toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin: 12px 0 6px; }
        .tabs { display: flex; flex-wrap: wrap; gap: 8px; }
        .tab { background: transparent; border: 1px solid rgba(255,255,255,0.1); opacity: .75; }
        .tab.active { background: rgba(229,112,0,0.2); border-color: rgba(229,112,0,0.6); color: #fb923c; opacity: 1; }
        .search { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12); color: inherit; border-radius: 10px; padding: 7px 12px; font-size: 13px; min-width: 220px; outline: none; }
        .search:focus { border-color: rgba(229,112,0,0.7); }
        .section-title { font-size: 12.5px; font-weight: 700; text-transform: uppercase; letter-spacing: .08em; opacity: .65; margin: 22px 0 10px; }
        .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 14px; }
        .card { background: var(--card-background-color, #1e293b); border: 1px solid rgba(255,255,255,0.08); border-radius: 16px; padding: 16px 18px; display: flex; flex-direction: column; gap: 10px; }
        .card.has-update { border-color: rgba(229,112,0,0.65); box-shadow: 0 0 0 1px rgba(229,112,0,0.22); }
        .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
        .card-title { font-weight: 700; font-size: 15px; line-height: 1.25; }
        .card-sub { font-size: 11.5px; opacity: .65; margin-top: 2px; }
        .bar-wrap { font-size: 12px; }
        .bar-label { display: flex; justify-content: space-between; opacity: .85; margin-bottom: 4px; }
        .bar { height: 7px; border-radius: 999px; background: rgba(255,255,255,0.08); overflow: hidden; }
        .bar > div { height: 100%; border-radius: 999px; transition: width .35s ease; }
        .card-progress { margin-top: 2px; }
        .release-box { font-size: 11.5px; line-height: 1.45; background: rgba(229,112,0,0.09); border: 1px solid rgba(229,112,0,0.25); border-radius: 10px; padding: 8px 10px; white-space: pre-wrap; max-height: 110px; overflow-y: auto; }
        .card-foot { display: flex; justify-content: space-between; align-items: center; margin-top: auto; gap: 8px; padding-top: 4px; flex-wrap: wrap; }
        .err-banner { background: rgba(239,68,68,0.14); border: 1px solid rgba(239,68,68,0.4); color: #fca5a5; border-radius: 12px; padding: 10px 14px; font-size: 12.5px; margin-bottom: 14px; }
        .empty { opacity: .65; font-size: 14px; padding: 24px 0; text-align: center; }
        .toast { position: fixed; bottom: 22px; right: 22px; z-index: 99; background: #111827; color: #f8fafc; border: 1px solid rgba(229,112,0,0.55); padding: 11px 16px; border-radius: 12px; font-size: 13px; font-weight: 600; box-shadow: 0 10px 28px rgba(0,0,0,0.45); }
      </style>

      <div class="wrap">
        <div class="hero">
          <div class="hero-top">
            <div class="brand">
              <div class="brand-icon">${icons.server}</div>
              <div>
                <h1>Proxmox Center</h1>
                <div class="meta">Letzte Prüfung: ${lastCheck} · Job: ${lastResult}</div>
              </div>
            </div>
            <div class="actions">
              ${statusBadge}
              ${rebootReq ? `<span class="badge danger">Neustart erforderlich</span>` : ""}
            </div>
          </div>

          ${(checking || updating) ? `
            <div class="live-progress">
              <div class="live-progress-head">
                <span>${liveProgressLabel}</span>
                <span>${progressPct > 0 ? `${progressPct} %` : "läuft…"}</span>
              </div>
              <div class="pbar"><div style="width:${liveProgressPct}%"></div></div>
            </div>
          ` : ""}

          <div class="kpis">
            <div class="kpi"><div class="kpi-label">Offene Updates</div><div class="kpi-val">${total}</div></div>
            <div class="kpi"><div class="kpi-label">PVE Version / Temp</div><div class="kpi-val">${hostAttrs.pve_version || "PVE"}${hostAttrs.cpu_temp ? ` · ${hostAttrs.cpu_temp}°C` : ""}</div></div>
            <div class="kpi"><div class="kpi-label">LXCs · VMs · Docker</div><div class="kpi-val">${lxcUpdates.length} · ${vmUpdates.length} · ${dockerUpdates.length}</div></div>
            <div class="kpi"><div class="kpi-label">Backup-Alter</div><div class="kpi-val">${backupAge === "–" ? "–" : `${backupAge} Tage`}</div></div>
          </div>

          <div class="actions">
            <button data-btn="button.proxmox_updates_jetzt_prufen" data-label="Update-Prüfung" ${checkBusy ? "disabled" : ""}>
              ${checkBusy ? icons.spin : icons.refresh} ${checkBusy ? "Prüft…" : "Jetzt prüfen"}
            </button>
            ${total > 0 ? `
              <button class="primary" data-btn="button.proxmox_alle_aktualisieren" data-label="Alle Updates" ${allBusy ? "disabled" : ""}>
                ${allBusy ? icons.spin : icons.update} ${allBusy ? "Aktualisiert…" : `Alle aktualisieren (${total})`}
              </button>
            ` : ""}
            <button class="danger" data-btn="button.proxmox_host_neustart" data-label="Host-Neustart" data-confirm="Proxmox Host (PVE) wirklich neu starten?" ${hostRebootBusy ? "disabled" : ""}>
              ${hostRebootBusy ? icons.spin : icons.power} ${hostRebootBusy ? "Startet neu…" : "Host Neustart"}
            </button>
          </div>
        </div>

        ${lastError ? `<div class="err-banner">Letzter Fehler: ${lastError}</div>` : ""}

        <div class="toolbar">
          <div class="tabs">
            <button class="tab sm ${this._filter === "all" ? "active" : ""}" data-filter="all">Alle</button>
            <button class="tab sm ${this._filter === "updates" ? "active" : ""}" data-filter="updates">Updates (${total})</button>
            <button class="tab sm ${this._filter === "lxc" ? "active" : ""}" data-filter="lxc">LXCs (${lxcUpdates.length})</button>
            <button class="tab sm ${this._filter === "vm" ? "active" : ""}" data-filter="vm">VMs (${vmUpdates.length})</button>
            <button class="tab sm ${this._filter === "docker" ? "active" : ""}" data-filter="docker">Docker (${dockerUpdates.length})</button>
          </div>
          <input id="search-input" class="search" type="search" placeholder="Suchen (Name, IP, Version…)" value="${this._search.replace(/"/g, "&quot;")}" />
        </div>

        ${showHost ? `
          <div class="section-title">Proxmox Host (PVE)</div>
          <div class="grid">
            <div class="card ${hostHasUpdate ? "has-update" : ""}">
              <div class="card-head">
                <div>
                  <div class="card-title">PVE Host</div>
                  <div class="card-sub">${hostAttrs.uptime ? `Uptime: ${hostAttrs.uptime}` : "Proxmox VE Node"}</div>
                </div>
                <span class="badge ${hostHasUpdate ? "orange" : "ok"}">${hostHasUpdate ? hostAttrs.latest_version || "Update" : "Aktuell"}</span>
              </div>
              <div class="pills">
                ${hostAttrs.pve_version ? `<span class="pill ver">${hostAttrs.pve_version}</span>` : ""}
                ${hostAttrs.kernel ? `<span class="pill">Kernel ${hostAttrs.kernel}</span>` : ""}
                ${hostAttrs.cpu_temp ? `<span class="pill">${hostAttrs.cpu_temp} °C</span>` : ""}
                ${hostAttrs.load ? `<span class="pill">Load ${hostAttrs.load}</span>` : ""}
              </div>
              ${this._renderBar("Disk", hostDisk, hostAttrs.disk_text || "")}
              ${this._renderBar("RAM", hostRam, hostAttrs.ram_text || "")}
              ${this._busy[hostUpdateId] ? `<div class="card-progress"><div class="pbar"><div style="width:65%"></div></div></div>` : ""}
              ${hostHasUpdate && hostAttrs.release_summary ? `<div class="release-box">${hostAttrs.release_summary}</div>` : ""}
              ${hostHasUpdate ? `
                <div class="card-foot">
                  <button class="sm primary" data-install="${hostUpdateId}" data-label="PVE Host" ${this._busy[hostUpdateId] ? "disabled" : ""}>
                    ${this._busy[hostUpdateId] ? icons.spin : icons.update} ${this._busy[hostUpdateId] ? "Installiert…" : "Installieren"}
                  </button>
                </div>
              ` : ""}
            </div>
          </div>
        ` : ""}

        ${filteredVms.length ? `
          <div class="section-title">Kompatible VMs (${filteredVms.length})</div>
          <div class="grid">
            ${filteredVms.map((id) => {
              const st = states[id];
              const a = st.attributes || {};
              const isOn = st.state === "on";
              const slug = id.replace(/^update\./, "");
              const name = a.friendly_name?.replace("Proxmox VM ", "") || id;
              const latest = a.latest_version || "aktuell";
              const disk = this._val(`sensor.${slug}_disk`, "–");
              const ram = this._val(`sensor.${slug}_ram`, "–");
              const isUpdBusy = Boolean(this._busy[id]);
              const rbId = `button.${slug}_neustart`;
              const isRbBusy = Boolean(this._busy[rbId]);
              return `
                <div class="card ${isOn ? "has-update" : ""}">
                  <div class="card-head">
                    <div>
                      <div class="card-title">${name}</div>
                      <div class="card-sub">${a.uptime ? `Uptime: ${a.uptime}` : "QEMU VM"}</div>
                    </div>
                    <span class="badge ${isOn ? "orange" : "ok"}">${isOn ? latest : "Aktuell"}</span>
                  </div>
                  <div class="pills">
                    ${a.os ? `<span class="pill ver">${a.os.replace("GNU/Linux ", "")}</span>` : ""}
                    ${a.ip ? `<span class="pill">${a.ip}</span>` : ""}
                    ${a.reboot_required ? `<span class="pill warn">Neustart nötig</span>` : ""}
                  </div>
                  ${this._renderBar("Disk", disk, a.disk_text || "")}
                  ${this._renderBar("RAM", ram, a.ram_text || "")}
                  ${(isUpdBusy || isRbBusy) ? `<div class="card-progress"><div class="pbar"><div style="width:65%"></div></div></div>` : ""}
                  ${isOn && a.release_summary ? `<div class="release-box">${a.release_summary}</div>` : ""}
                  <div class="card-foot">
                    ${isOn ? `
                      <button class="sm primary" data-install="${id}" data-label="${name}" ${isUpdBusy ? "disabled" : ""}>
                        ${isUpdBusy ? icons.spin : icons.update} ${isUpdBusy ? "Installiert…" : "Aktualisieren"}
                      </button>
                    ` : `<span></span>`}
                    <button class="sm" data-btn="${rbId}" data-label="Neustart ${name}" data-confirm="VM ${name} wirklich neu starten?" ${isRbBusy ? "disabled" : ""}>
                      ${isRbBusy ? icons.spin : icons.restart} ${isRbBusy ? "Startet neu…" : "Neustart"}
                    </button>
                  </div>
                </div>
              `;
            }).join("")}
          </div>
        ` : ""}

        ${filteredLxcs.length ? `
          <div class="section-title">LXC Container (${filteredLxcs.length})</div>
          <div class="grid">
            ${filteredLxcs.map((id) => {
              const st = states[id];
              const a = st.attributes || {};
              const isOn = st.state === "on";
              const slug = id.replace(/^update\./, "");
              const name = a.friendly_name?.replace("Proxmox LXC ", "") || id;
              const latest = a.latest_version || "aktuell";
              const disk = this._val(`sensor.${slug}_disk`, "–");
              const ram = this._val(`sensor.${slug}_ram`, "–");
              const isUpdBusy = Boolean(this._busy[id]);
              const rbId = `button.${slug}_neustart`;
              const isRbBusy = Boolean(this._busy[rbId]);
              return `
                <div class="card ${isOn ? "has-update" : ""}">
                  <div class="card-head">
                    <div>
                      <div class="card-title">${name}</div>
                      <div class="card-sub">${a.uptime ? `Uptime: ${a.uptime}` : "LXC Container"}</div>
                    </div>
                    <span class="badge ${isOn ? "orange" : "ok"}">${isOn ? latest : "Aktuell"}</span>
                  </div>
                  <div class="pills">
                    ${a.os ? `<span class="pill ver">${a.os.replace("GNU/Linux ", "")}</span>` : ""}
                    ${a.ip ? `<span class="pill">${a.ip}</span>` : ""}
                  </div>
                  ${this._renderBar("Disk", disk, a.disk_text || "")}
                  ${this._renderBar("RAM", ram, a.ram_text || "")}
                  ${(isUpdBusy || isRbBusy) ? `<div class="card-progress"><div class="pbar"><div style="width:65%"></div></div></div>` : ""}
                  ${isOn && a.release_summary ? `<div class="release-box">${a.release_summary}</div>` : ""}
                  <div class="card-foot">
                    ${isOn ? `
                      <button class="sm primary" data-install="${id}" data-label="${name}" ${isUpdBusy ? "disabled" : ""}>
                        ${isUpdBusy ? icons.spin : icons.update} ${isUpdBusy ? "Installiert…" : "Aktualisieren"}
                      </button>
                    ` : `<span></span>`}
                    <button class="sm" data-btn="${rbId}" data-label="Neustart ${name}" data-confirm="LXC ${name} wirklich neu starten?" ${isRbBusy ? "disabled" : ""}>
                      ${isRbBusy ? icons.spin : icons.restart} ${isRbBusy ? "Startet neu…" : "Neustart"}
                    </button>
                  </div>
                </div>
              `;
            }).join("")}
          </div>
        ` : ""}

        ${filteredDockers.length ? `
          <div class="section-title">Docker-Compose Stacks (${filteredDockers.length})</div>
          <div class="grid">
            ${filteredDockers.map((id) => {
              const st = states[id];
              const a = st.attributes || {};
              const isOn = st.state === "on";
              const name = a.friendly_name?.replace("Proxmox Docker ", "") || id;
              const installed = a.installed_version || "aktuell";
              const latest = a.latest_version || "aktuell";
              const imgs = a.images || [];
              const runTxt = a.containers_total ? `${a.containers_running ?? 0}/${a.containers_total} running` : `${imgs.length} Image(s)`;
              const isUpdBusy = Boolean(this._busy[id]);
              return `
                <div class="card ${isOn ? "has-update" : ""}">
                  <div class="card-head">
                    <div>
                      <div class="card-title">${name}</div>
                      <div class="card-sub">${a.dir || "Docker Compose"}</div>
                    </div>
                    <span class="badge ${isOn ? "orange" : "ok"}">${isOn ? `${installed} → ${latest}` : "Aktuell"}</span>
                  </div>
                  <div class="pills">
                    <span class="pill ver">Version: ${installed}</span>
                    <span class="pill">${runTxt}</span>
                  </div>
                  ${isUpdBusy ? `<div class="card-progress"><div class="pbar"><div style="width:65%"></div></div></div>` : ""}
                  ${isOn && a.release_summary ? `<div class="release-box">${a.release_summary}</div>` : ""}
                  ${(isOn || a.release_url) ? `
                    <div class="card-foot">
                      ${isOn ? `
                        <button class="sm primary" data-install="${id}" data-label="${name}" ${isUpdBusy ? "disabled" : ""}>
                          ${isUpdBusy ? icons.spin : icons.update} ${isUpdBusy ? "Aktualisiert…" : "Image aktualisieren"}
                        </button>
                      ` : `<span></span>`}
                      ${a.release_url ? `<a class="btn sm" href="${a.release_url}" target="_blank" rel="noopener">${icons.ext} Releases</a>` : ""}
                    </div>
                  ` : ""}
                </div>
              `;
            }).join("")}
          </div>
        ` : ""}

        ${!showHost && !filteredVms.length && !filteredLxcs.length && !filteredDockers.length ? `<div class="empty">Keine Einträge für diesen Filter.</div>` : ""}
      </div>

      ${this._toast ? `<div class="toast">${this._toast}</div>` : ""}
    `;

    const inp = this.shadowRoot.getElementById("search-input");
    if (inp) {
      if (focusedInput) {
        inp.focus();
        if (selStart !== null) inp.setSelectionRange(selStart, selStart);
      }
      inp.addEventListener("input", (e) => {
        this._search = e.target.value;
        this._render();
      });
    }
    this.shadowRoot.querySelectorAll("button[data-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._filter = btn.dataset.filter;
        this._render();
      });
    });
    this.shadowRoot.querySelectorAll("button[data-btn]").forEach((btn) => {
      btn.addEventListener("click", () =>
        this._press(btn.dataset.btn, btn.dataset.label || "Aktion", btn.dataset.confirm || null)
      );
    });
    this.shadowRoot.querySelectorAll("button[data-install]").forEach((btn) => {
      btn.addEventListener("click", () => this._install(btn.dataset.install, btn.dataset.label || "Update"));
    });
  }
}

customElements.define("proxmox-updates-panel", ProxmoxUpdatesPanel);
