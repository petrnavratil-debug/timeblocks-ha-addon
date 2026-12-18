const DAY_NAMES = ["Po", "Út", "St", "Čt", "Pá", "So", "Ne"];
const SNAP_MINUTES = 15;
const TRACK_PAD_Y = 6;
const LANE_HEIGHT = 36;
const LANE_GAP = 6;
const NEW_LANE_SPACE = 32;

const state = {
  status: null,
  entities: [],
  tempSensors: [],
  solarBatterySensors: [],
  solarPowerSensors: [],
  solarVoltageSensors: [],
  weatherEntities: [],
  conditionEntities: [],
  modes: [],
  schedules: [],
  logs: [],
  selectedDay: "all",
  zoomed: false,
  dragState: null,
};

function apiUrl(path) {
  // Relative path guarantees compatibility with Home Assistant Ingress subpaths
  return `./${path.replace(/^\/+/, "")}`;
}

async function apiFetch(path, options = {}) {
  const resp = await fetch(apiUrl(path), {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!resp.ok) {
    let detail = `Chyba ${resp.status}`;
    try {
      const err = await resp.json();
      detail = err.detail || JSON.stringify(err);
    } catch {
      detail = await resp.text();
    }
    throw new Error(detail);
  }
  const contentType = resp.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return resp.json();
  }
  return resp.text();
}

function showToast(message, isError = false) {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${isError ? "error" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

function timeToMinutes(hhmm, allow2400 = false) {
  if (allow2400 && hhmm === "24:00") return 1440;
  const [h, m] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

function minutesToTime(mins, allow2400 = false) {
  const clamped = Math.max(0, Math.min(allow2400 ? 1440 : 1439, Math.round(mins)));
  if (clamped === 1440) return "24:00";
  const h = Math.floor(clamped / 60);
  const m = clamped % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

function snapMinutes(mins) {
  return Math.round(mins / SNAP_MINUTES) * SNAP_MINUTES;
}

function formatDaysShort(days) {
  const sorted = [...days].sort((a, b) => a - b);
  if (sorted.length === 7) return "Každý den";
  if (sorted.join(",") === "0,1,2,3,4") return "Po–Pá";
  if (sorted.join(",") === "5,6") return "Víkend";
  return sorted.map((d) => DAY_NAMES[d]).join(", ");
}

function entityMap() {
  const map = new Map();
  for (const e of state.entities) map.set(e.entity_id, e);
  return map;
}

function resolveBlockTimes(block) {
  const sunriseM = state.status?.sunrise_minutes ?? 7 * 60 + 45;
  const sunsetM = state.status?.sunset_minutes ?? 16 * 60 + 5;

  let startM;
  if (block.start_mode === "sunrise") {
    startM = Math.max(0, Math.min(1439, sunriseM + (block.start_offset || 0)));
  } else if (block.start_mode === "sunset") {
    startM = Math.max(0, Math.min(1439, sunsetM + (block.start_offset || 0)));
  } else {
    startM = timeToMinutes(block.start_time);
  }

  let endM;
  if (block.end_mode === "sunrise") {
    endM = Math.max(0, Math.min(1439, sunriseM + (block.end_offset || 0)));
  } else if (block.end_mode === "sunset") {
    endM = Math.max(0, Math.min(1439, sunsetM + (block.end_offset || 0)));
  } else {
    endM = timeToMinutes(block.end_time, true);
  }

  return { startM, endM };
}

function formatEndpointLabel(mode, timeStr, offset) {
  if (mode === "sunrise" || mode === "sunset") {
    const base = mode === "sunrise" ? "🌅 Východ" : "🌇 Západ";
    if (!offset) return base;
    return `${base} ${offset > 0 ? `+${offset}` : offset}m`;
  }
  return timeStr;
}

function formatBlockTimeRange(block) {
  const s = formatEndpointLabel(block.start_mode, block.start_time, block.start_offset);
  const e = formatEndpointLabel(block.end_mode, block.end_time, block.end_offset);
  return `${s} – ${e}`;
}

function blockMatchesDayFilter(block) {
  if (state.selectedDay === "all") return true;
  const dayNum = Number(state.selectedDay);
  if (block.days.includes(dayNum)) return true;
  const { startM, endM } = resolveBlockTimes(block);
  if (endM < startM) {
    const prevDay = (dayNum + 6) % 7;
    return block.days.includes(prevDay);
  }
  return false;
}

function getVisualSegments(block) {
  const { startM, endM } = resolveBlockTimes(block);
  if (endM === startM) return [];
  if (endM > startM) {
    return [{ startM, endM, part: "full" }];
  }
  // Overnight block: show evening part + morning tail
  if (state.selectedDay === "all") {
    return [
      { startM, endM: 1440, part: "overnight-start" },
      { startM: 0, endM, part: "overnight-end" },
    ];
  }
  const dayNum = Number(state.selectedDay);
  const prevDay = (dayNum + 6) % 7;
  const segs = [];
  if (block.days.includes(dayNum)) {
    segs.push({ startM, endM: 1440, part: "overnight-start" });
  }
  if (block.days.includes(prevDay) && endM > 0) {
    segs.push({ startM: 0, endM, part: "overnight-end" });
  }
  return segs;
}

async function loadAll() {
  try {
    const [
      statusData,
      entitiesData,
      tempSensorsData,
      solarSensorsData,
      condEntitiesData,
      modesData,
      schedulesData,
    ] = await Promise.all([
      apiFetch("api/status"),
      apiFetch("api/entities"),
      apiFetch("api/temp-sensors"),
      apiFetch("api/solar-sensors"),
      apiFetch("api/condition-entities"),
      apiFetch("api/modes"),
      apiFetch("api/schedules"),
    ]);
    state.status = statusData;
    state.entities = entitiesData.entities || [];
    state.tempSensors = tempSensorsData.sensors || [];
    state.solarBatterySensors = solarSensorsData.battery_sensors || [];
    state.solarPowerSensors = solarSensorsData.power_sensors || [];
    state.solarVoltageSensors = solarSensorsData.voltage_sensors || [];
    state.weatherEntities = solarSensorsData.weather_entities || [];
    state.conditionEntities = condEntitiesData.entities || [];
    state.modes = modesData.modes || [];
    state.schedules = schedulesData.schedules || [];
    renderStatus();
    renderModesBar();
    renderDemoTempBar();
    renderSchedules();
  } catch (err) {
    showToast(`Nepodařilo se načíst data: ${err.message}`, true);
  }
}

async function loadLogs() {
  try {
    const data = await apiFetch("api/logs");
    state.logs = data.logs || [];
    renderLogs();
  } catch (err) {
    showToast(`Chyba načtení historie: ${err.message}`, true);
  }
}

function renderStatus() {
  if (!state.status) return;
  const dot = document.getElementById("statusDot");
  const text = document.getElementById("statusText");
  const clock = document.getElementById("clockPill");

  dot.className = "dot";
  if (state.status.mode === "demo") {
    dot.classList.add("demo");
    text.textContent = `Demo režim • ${state.status.location_name}`;
  } else if (state.status.connected) {
    dot.classList.add("ok");
    text.textContent = `Připojeno k HA • ${state.status.location_name}`;
  } else {
    dot.classList.add("err");
    text.textContent = "HA nedostupný";
  }

  const dayLabel = DAY_NAMES[state.status.current_weekday] || "";
  clock.textContent = `${dayLabel} ${state.status.current_time.slice(0, 5)} (${state.status.time_zone})`;
  const verBadge = document.getElementById("versionBadge");
  if (verBadge && state.status.version) {
    verBadge.textContent = `v${state.status.version}`;
  }
}

function renderDemoTempBar() {
  const bar = document.getElementById("demoTempBar");
  if (!bar) return;
  if (state.status?.mode !== "demo" || !state.tempSensors.length) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  const select = document.getElementById("demoSensorSelect");
  const prevSelected = select.value;
  select.innerHTML = "";
  for (const s of state.tempSensors) {
    const opt = document.createElement("option");
    opt.value = s.entity_id;
    const tText = s.current_temp != null ? `${s.current_temp} ${s.unit}` : "?";
    opt.textContent = `${s.friendly_name} (${tText})`;
    if (s.entity_id === prevSelected) opt.selected = true;
    select.appendChild(opt);
  }
  const activeSensor =
    state.tempSensors.find((s) => s.entity_id === select.value) || state.tempSensors[0];
  if (activeSensor && activeSensor.current_temp != null) {
    document.getElementById("demoTempInput").value = activeSensor.current_temp;
  }
}

function formatTempBadge(block) {
  if (!block.temp_rule || !block.temp_rule.enabled) return "";
  const op = block.temp_rule.mode === "below" ? "<" : ">";
  return `🌡 ${op}${block.temp_rule.target_temp}°C`;
}

function formatSolarBadge(block) {
  if (!block.solar_rule || !block.solar_rule.enabled) return "";
  const parts = [];
  if (block.solar_rule.battery_entity_id) {
    parts.push(`🔋≥${block.solar_rule.battery_on_pct}%`);
  }
  if (block.solar_rule.power_entity_id) {
    parts.push(`☀️≥${block.solar_rule.power_on_w}W`);
  }
  if (block.solar_rule.voltage_entity_id) {
    parts.push(`≥${block.solar_rule.voltage_min_v}V`);
  }
  if (block.solar_rule.probe_mode) {
    parts.push("⚡test");
  }
  if (block.solar_rule.weather_entity_id) {
    parts.push("🌤️");
  }
  return parts.join(" ");
}

function tempSensorMap() {
  const map = new Map();
  for (const s of state.tempSensors) map.set(s.entity_id, s);
  return map;
}

function modeMap() {
  const map = new Map();
  for (const m of state.modes) map.set(m.id, m);
  return map;
}

function formatShortDate(dateStr, recurring) {
  if (!dateStr) return "";
  const parts = dateStr.split("-");
  if (parts.length === 2) return `${Number(parts[1])}.${Number(parts[0])}.`;
  if (recurring) return `${Number(parts[2])}.${Number(parts[1])}.`;
  return `${Number(parts[2])}.${Number(parts[1])}.${parts[0]}`;
}

function renderModesBar() {
  const container = document.getElementById("modesList");
  if (!container) return;
  container.innerHTML = "";
  for (const mode of state.modes) {
    const group = document.createElement("div");
    group.className = `mode-chip-group ${mode.active ? "active" : ""}`;
    group.style.setProperty("--mode-color", mode.color || "#03a9f4");

    const reasonLabels = (mode.active_reasons || []).map((r) =>
      r === "manual" ? "ručně" : r === "date" ? "datum" : "HA"
    );
    let dateNote = "";
    if (mode.date_range?.enabled) {
      dateNote = `${formatShortDate(mode.date_range.start_date, mode.date_range.recurring_yearly)}–${formatShortDate(
        mode.date_range.end_date,
        mode.date_range.recurring_yearly
      )}`;
    }
    const metaText = reasonLabels.length
      ? `(${reasonLabels.join(" + ")})`
      : dateNote
      ? `(${dateNote})`
      : "";

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = "mode-chip-toggle";
    toggleBtn.title = mode.enabled
      ? "Kliknutím vypneš ruční zapnutí režimu"
      : "Kliknutím ručně zapneš režim";
    toggleBtn.innerHTML = `
      <span>${escapeHtml(mode.icon || "🏷️")} ${escapeHtml(mode.name)}</span>
      ${metaText ? `<span class="mode-chip-meta">${escapeHtml(metaText)}</span>` : ""}
    `;
    toggleBtn.addEventListener("click", () => toggleModeManual(mode));

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "mode-chip-edit";
    editBtn.title = "Nastavit režim a datumové období";
    editBtn.textContent = "⚙";
    editBtn.addEventListener("click", () => openModeModal(mode));

    group.appendChild(toggleBtn);
    group.appendChild(editBtn);
    container.appendChild(group);
  }
}

async function toggleModeManual(mode) {
  try {
    await apiFetch(`api/modes/${mode.id}`, {
      method: "PUT",
      body: JSON.stringify({ enabled: !mode.enabled }),
    });
    showToast(!mode.enabled ? `Režim „${mode.name}“ zapnut` : `Ruční zapnutí „${mode.name}“ vypnuto`);
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderSchedules() {
  const container = document.getElementById("schedulesList");
  container.innerHTML = "";

  if (!state.schedules.length) {
    container.innerHTML = `
      <div class="empty-state">
        <h2>Zatím tu není žádný časový plán</h2>
        <p>
          Vyber zařízení z Home Assistantu a jednoduše na časové ose vyznač, od kdy do kdy se má sepnout.
          Můžeš začít čistým plánem nebo vyzkoušet rychlou šablonu:
        </p>
        <div class="template-buttons">
          <button class="btn btn-primary" id="tplNewBtn">+ Vytvořit první plán</button>
          <button class="btn btn-secondary" data-template="boiler">Šablona: Ohřev bojleru</button>
          <button class="btn btn-secondary" data-template="heating">Šablona: Topení (čas + teplota)</button>
          <button class="btn btn-secondary" data-template="nightlight">Šablona: Noční světlo (přes půlnoc)</button>
        </div>
      </div>
    `;
    document.getElementById("tplNewBtn")?.addEventListener("click", () => openScheduleModal());
    container.querySelectorAll("[data-template]").forEach((btn) => {
      btn.addEventListener("click", () => createTemplateSchedule(btn.dataset.template));
    });
    return;
  }

  const eMap = entityMap();
  const sMap = tempSensorMap();
  const mMap = modeMap();
  const nowMinutes = state.status
    ? timeToMinutes(state.status.current_time.slice(0, 5))
    : new Date().getHours() * 60 + new Date().getMinutes();

  for (const schedule of state.schedules) {
    const entity = eMap.get(schedule.entity_id);
    const entityState = entity ? entity.state : "neznámý";
    const inTimeWindow = Boolean(schedule.active_block_id);
    const isOutputActive = Boolean(schedule.output_active);
    const modeAllowed = schedule.mode_allowed !== false;
    const activeBlock = schedule.blocks.find((b) => b.id === schedule.active_block_id);
    const isBoost = Boolean(schedule.boost_active);
    const waitingTemp =
      inTimeWindow && !isOutputActive && !isBoost && Boolean(activeBlock?.temp_rule?.enabled);
    const waitingSolar =
      inTimeWindow && !isOutputActive && !isBoost && Boolean(activeBlock?.solar_rule?.enabled);

    const incNames = (schedule.mode_ids || [])
      .map((id) => mMap.get(id))
      .filter(Boolean)
      .map((m) => `${m.icon || ""} ${m.name}`.trim());
    const excNames = (schedule.exclude_mode_ids || [])
      .map((id) => mMap.get(id))
      .filter(Boolean)
      .map((m) => `${m.icon || ""} ${m.name}`.trim());
    const modeSummaryParts = [];
    if (incNames.length) modeSummaryParts.push(`Jen: ${incNames.join(", ")}`);
    if (excNames.length) modeSummaryParts.push(`Pozastavit při: ${excNames.join(", ")}`);

    const card = document.createElement("article");
    card.className = `schedule-card ${schedule.enabled && modeAllowed ? "" : "disabled"}`;

    const header = document.createElement("div");
    header.className = "card-header";
    header.innerHTML = `
      <div>
        <div class="card-title-row">
          <h2 class="card-title">${escapeHtml(schedule.name)}</h2>
          ${isBoost ? `<span class="badge boost-badge">⚡ Boost (${schedule.boost_remaining_minutes || 1} min)</span>` : ""}
          ${isOutputActive && !isBoost ? '<span class="badge active-now">● Právě běží</span>' : ""}
          ${!modeAllowed && !isBoost ? '<span class="badge paused-mode">⏸ Pozastaveno režimem</span>' : ""}
          ${waitingSolar ? '<span class="badge waiting-temp">☀️ Čeká na FVE přebytek</span>' : ""}
          ${waitingTemp && !waitingSolar ? '<span class="badge waiting-temp">🌡 V okně (teplota OK)</span>' : ""}
          ${schedule.enforce_state ? '<span class="badge enforce-badge" title="Automaticky opravuje stav při výpadku nebo nesouladu s HA">🛡️ Hlídání stavu</span>' : ""}
          <span class="badge ${entityState === "on" || entityState === "open" ? "entity-on" : ""}">
            Stav v HA: ${escapeHtml(entityState)}
          </span>
        </div>
        <div class="card-meta">
          ${escapeHtml(schedule.entity_id)}
          ${modeSummaryParts.length ? ` • ${escapeHtml(modeSummaryParts.join(" | "))}` : ""}
        </div>
      </div>
      <div class="card-actions">
        <label class="switch" title="${schedule.enabled ? "Plán je aktivní" : "Plán je pozastaven"}">
          <input type="checkbox" ${schedule.enabled ? "checked" : ""} data-action="toggle" />
          <span class="slider"></span>
        </label>
        <button class="btn btn-secondary btn-sm" data-action="add-block">+ Přidat bloček</button>
        <button class="btn ${schedule.enforce_state ? "btn-primary" : "btn-secondary"} btn-sm" data-action="toggle-enforce" title="Automaticky zopakuje příkaz, pokud se reálný stav v HA rozchází s plánem">
          🛡️ ${schedule.enforce_state ? "Hlídání ZAP" : "Hlídání VYP"}
        </button>
        ${
          isBoost
            ? '<button class="btn btn-danger btn-sm" data-action="cancel-boost">Zrušit Boost</button>'
            : '<button class="btn btn-boost btn-sm" data-action="boost-60" title="Dočasně zapnout na 1 hodinu mimo plán">⚡ Boost 1h</button>'
        }
        <button class="btn btn-secondary btn-sm" data-action="test-on" title="Okamžitě zapnout v HA">Test Zap</button>
        <button class="btn btn-secondary btn-sm" data-action="test-off" title="Okamžitě vypnout v HA">Test Vyp</button>
        <button class="btn btn-secondary btn-sm" data-action="yaml">YAML</button>
        <button class="btn btn-secondary btn-sm" data-action="edit">Upravit</button>
        <button class="btn btn-danger btn-sm" data-action="delete">Smazat</button>
      </div>
    `;

    header.querySelector('[data-action="toggle"]').addEventListener("change", (ev) => {
      toggleScheduleEnabled(schedule, ev.target.checked);
    });
    header.querySelector('[data-action="add-block"]').addEventListener("click", () => {
      openBlockModal(schedule.id, null);
    });
    header.querySelector('[data-action="toggle-enforce"]').addEventListener("click", () => {
      toggleScheduleEnforce(schedule);
    });
    header.querySelector('[data-action="boost-60"]')?.addEventListener("click", () => {
      startBoost(schedule.id, 60);
    });
    header.querySelector('[data-action="cancel-boost"]')?.addEventListener("click", () => {
      cancelBoost(schedule.id);
    });
    header.querySelector('[data-action="test-on"]').addEventListener("click", () => {
      runTestAction(schedule.id, "on");
    });
    header.querySelector('[data-action="test-off"]').addEventListener("click", () => {
      runTestAction(schedule.id, "off");
    });
    header.querySelector('[data-action="yaml"]').addEventListener("click", () => {
      openYamlModal(schedule.id, schedule.name);
    });
    header.querySelector('[data-action="edit"]').addEventListener("click", () => {
      openScheduleModal(schedule);
    });
    header.querySelector('[data-action="delete"]').addEventListener("click", () => {
      deleteSchedule(schedule);
    });

    card.appendChild(header);

    // 24h timeline
    const timelineWrap = document.createElement("div");
    timelineWrap.className = "timeline-wrapper";

    const timelineScroll = document.createElement("div");
    timelineScroll.className = "timeline-scroll";
    const timelineInner = document.createElement("div");
    timelineInner.className = `timeline-inner ${state.zoomed ? "zoomed" : ""}`;

    const hoursRow = document.createElement("div");
    hoursRow.className = "timeline-hours";
    const hourStep = state.zoomed ? 1 : 2;
    for (let h = 0; h <= 24; h += hourStep) {
      const lbl = document.createElement("span");
      lbl.className = "timeline-hour-label";
      lbl.style.left = `${(h / 24) * 100}%`;
      lbl.textContent = `${String(h).padStart(2, "0")}:00`;
      hoursRow.appendChild(lbl);
    }
    timelineInner.appendChild(hoursRow);

    const track = document.createElement("div");
    track.className = "timeline-track";
    track.dataset.scheduleId = schedule.id;

    const visibleBlocks = schedule.blocks.filter(blockMatchesDayFilter);
    const trackHeight =
      visibleBlocks.length > 0
        ? TRACK_PAD_Y * 2 + visibleBlocks.length * (LANE_HEIGHT + LANE_GAP) + NEW_LANE_SPACE
        : 54;
    track.style.height = `${trackHeight}px`;

    // Current time marker
    const nowLine = document.createElement("div");
    nowLine.className = "now-line";
    nowLine.style.left = `${(nowMinutes / 1440) * 100}%`;
    nowLine.title = `Aktuální čas: ${minutesToTime(nowMinutes)}`;
    track.appendChild(nowLine);

    // Render blocks stacked vertically in separate lanes so they never overlap
    visibleBlocks.forEach((block, laneIndex) => {
      const laneTop = TRACK_PAD_Y + laneIndex * (LANE_HEIGHT + LANE_GAP);
      if (laneIndex > 0) {
        const divider = document.createElement("div");
        divider.className = "lane-divider";
        divider.style.top = `${laneTop - Math.floor(LANE_GAP / 2)}px`;
        track.appendChild(divider);
      }

      const segments = getVisualSegments(block);
      const { startM, endM } = resolveBlockTimes(block);
      const isOvernight = endM < startM;
      const isSunBased = (block.start_mode && block.start_mode !== "fixed") || (block.end_mode && block.end_mode !== "fixed");

      for (const seg of segments) {
        const leftPct = (seg.startM / 1440) * 100;
        const segDuration = seg.endM - seg.startM;
        const widthPct = (segDuration / 1440) * 100;
        const isShortBlock = state.zoomed ? segDuration < 30 : segDuration < 60;
        const blockEl = document.createElement("div");
        blockEl.className = `time-block ${isShortBlock ? "short-block" : ""} ${
          !block.enabled ? "inactive-block" : ""
        } ${schedule.active_block_id === block.id ? "running-block" : ""}`;
        blockEl.style.top = `${laneTop}px`;
        blockEl.style.height = `${LANE_HEIGHT}px`;
        blockEl.style.left = `${leftPct}%`;
        blockEl.style.width = `${Math.max(widthPct, 1.2)}%`;
        blockEl.style.backgroundColor = block.color || "#3b82f6";
        const tempBadge = formatTempBadge(block);
        const solarBadge = formatSolarBadge(block);
        const condBadge = block.condition_rule?.enabled ? "🔗" : "";
        const timeRangeLabel = formatBlockTimeRange(block);
        blockEl.title = `${timeRangeLabel} (${formatDaysShort(block.days)})${
          solarBadge ? " • " + solarBadge : ""
        }${tempBadge ? " • " + tempBadge : ""}${condBadge ? " • podmínka" : ""}${
          block.label ? " • " + block.label : ""
        }`;

        const textSpan = document.createElement("span");
        textSpan.className = "block-text";
        const iconPrefix = isOvernight ? "🌙 " : "";
        const timePart = `${iconPrefix}${minutesToTime(startM)}–${minutesToTime(endM, true)}`;
        const extras = [solarBadge, tempBadge, condBadge, block.label].filter(Boolean).join(" · ");
        textSpan.textContent = extras && widthPct > 12 ? `${timePart} · ${extras}` : timePart;
        blockEl.appendChild(textSpan);

        if (!isOvernight && !isSunBased) {
          const leftHandle = document.createElement("div");
          leftHandle.className = "resize-handle left";
          leftHandle.addEventListener("pointerdown", (ev) =>
            startResizeDrag(ev, schedule, block, "left", track, blockEl, textSpan)
          );
          blockEl.appendChild(leftHandle);

          const rightHandle = document.createElement("div");
          rightHandle.className = "resize-handle right";
          rightHandle.addEventListener("pointerdown", (ev) =>
            startResizeDrag(ev, schedule, block, "right", track, blockEl, textSpan)
          );
          blockEl.appendChild(rightHandle);
        }

        blockEl.addEventListener("pointerdown", (ev) => {
          if (ev.target.classList.contains("resize-handle")) return;
          startMoveOrClickBlock(
            ev,
            schedule,
            block,
            track,
            blockEl,
            textSpan,
            isOvernight || isSunBased || isShortBlock
          );
        });

        track.appendChild(blockEl);
      }
    });

    // Drag on empty track to create new block
    track.addEventListener("pointerdown", (ev) => {
      if (ev.target !== track) return;
      startCreateDrag(ev, schedule, track, visibleBlocks.length);
    });

    timelineInner.appendChild(track);
    timelineScroll.appendChild(timelineInner);
    timelineWrap.appendChild(timelineScroll);

    // Summary pills below timeline
    const summary = document.createElement("div");
    summary.className = "blocks-summary";
    if (!schedule.blocks.length) {
      summary.innerHTML = `<span class="field-hint">Zatím žádné časové bločky — táhni po ose nebo klikni na „+ Přidat bloček“.</span>`;
    } else {
      for (const block of schedule.blocks) {
        const pill = document.createElement("button");
        pill.type = "button";
        pill.className = `block-pill ${!block.enabled ? "inactive-block" : ""}`;
        const tempBadge = formatTempBadge(block);
        const solarBadge = formatSolarBadge(block);
        const condBadge = block.condition_rule?.enabled
          ? `🔗 ${block.condition_rule.entity_id}`
          : "";
        const sensorInfo = block.temp_rule?.enabled ? sMap.get(block.temp_rule.sensor_entity_id) : null;
        const liveTemp =
          sensorInfo && sensorInfo.current_temp != null ? ` (aktuálně ${sensorInfo.current_temp} ${sensorInfo.unit})` : "";
        pill.innerHTML = `
          <span class="block-color-dot" style="background:${escapeHtml(block.color || "#3b82f6")}"></span>
          <strong>${escapeHtml(formatBlockTimeRange(block))}</strong>
          ${!block.enabled ? '<span class="block-days">(vypnuto)</span>' : ""}
          ${solarBadge ? `<span class="pill-solar-badge">${escapeHtml(solarBadge)}</span>` : ""}
          ${tempBadge ? `<span class="pill-temp-badge">${escapeHtml(tempBadge + liveTemp)}</span>` : ""}
          ${condBadge ? `<span class="block-days">${escapeHtml(condBadge)}</span>` : ""}
          ${block.label ? `<span>${escapeHtml(block.label)}</span>` : ""}
          <span class="block-days">(${formatDaysShort(block.days)})</span>
        `;
        pill.addEventListener("click", () => openBlockModal(schedule.id, block));
        summary.appendChild(pill);
      }
    }
    timelineWrap.appendChild(summary);
    card.appendChild(timelineWrap);
    container.appendChild(card);
  }
}

function getMinutesFromPointer(ev, track) {
  const rect = track.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
  return snapMinutes(ratio * 1440);
}

function startCreateDrag(ev, schedule, track, nextLaneIndex = 0) {
  ev.preventDefault();
  const anchorM = Math.min(1425, getMinutesFromPointer(ev, track));
  let currentM = Math.min(1440, anchorM + 60);

  const draft = document.createElement("div");
  draft.className = "draft-block";
  draft.style.top = `${TRACK_PAD_Y + nextLaneIndex * (LANE_HEIGHT + LANE_GAP)}px`;
  draft.style.height = `${LANE_HEIGHT}px`;
  track.appendChild(draft);

  const updateDraft = () => {
    const startM = Math.min(anchorM, currentM);
    const endM = Math.max(anchorM, currentM);
    draft.style.left = `${(startM / 1440) * 100}%`;
    draft.style.width = `${(Math.max(15, endM - startM) / 1440) * 100}%`;
    draft.textContent = `${minutesToTime(startM)} – ${minutesToTime(Math.max(startM + 15, endM), true)}`;
  };
  updateDraft();

  let moved = false;
  const onMove = (moveEv) => {
    moved = true;
    currentM = getMinutesFromPointer(moveEv, track);
    updateDraft();
  };

  const onUp = async () => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    draft.remove();

    let startM = moved ? Math.min(anchorM, currentM) : anchorM;
    let endM = moved ? Math.max(anchorM, currentM) : Math.min(1440, anchorM + 60);
    if (endM - startM < 15) {
      endM = Math.min(1440, startM + 60);
      if (endM - startM < 15) startM = 1425;
    }

    const defaultDays = state.selectedDay === "all" ? [0, 1, 2, 3, 4, 5, 6] : [Number(state.selectedDay)];
    const newBlock = {
      start_time: minutesToTime(startM),
      end_time: minutesToTime(endM, true),
      days: defaultDays,
      enabled: true,
      color: "#3b82f6",
      label: "",
    };
    await saveBlocksForSchedule(schedule, [...schedule.blocks, newBlock]);
  };

  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

function startResizeDrag(ev, schedule, block, side, track, blockEl, textSpan) {
  ev.preventDefault();
  ev.stopPropagation();

  let startM = timeToMinutes(block.start_time);
  let endM = timeToMinutes(block.end_time, true);

  const onMove = (moveEv) => {
    const pointerM = getMinutesFromPointer(moveEv, track);
    if (side === "left") {
      startM = Math.min(pointerM, endM - 15);
    } else {
      endM = Math.max(pointerM, startM + 15);
    }
    blockEl.style.left = `${(startM / 1440) * 100}%`;
    blockEl.style.width = `${((endM - startM) / 1440) * 100}%`;
    textSpan.textContent = `${minutesToTime(startM)}–${minutesToTime(endM, true)}`;
  };

  const onUp = async () => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);

    const updatedBlocks = schedule.blocks.map((b) =>
      b.id === block.id
        ? { ...b, start_time: minutesToTime(startM), end_time: minutesToTime(endM, true) }
        : b
    );
    await saveBlocksForSchedule(schedule, updatedBlocks);
  };

  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

function startMoveOrClickBlock(ev, schedule, block, track, blockEl, textSpan, isOvernight) {
  ev.preventDefault();
  const startPointerM = getMinutesFromPointer(ev, track);
  const origStartM = timeToMinutes(block.start_time);
  const origEndM = timeToMinutes(block.end_time, true);
  const duration = origEndM - origStartM;

  let newStartM = origStartM;
  let newEndM = origEndM;
  let hasMoved = false;

  const onMove = (moveEv) => {
    if (isOvernight) return; // Overnight blocks edited via modal for clarity
    const curM = getMinutesFromPointer(moveEv, track);
    const delta = curM - startPointerM;
    if (Math.abs(delta) >= 15) hasMoved = true;
    if (!hasMoved) return;

    newStartM = Math.max(0, Math.min(1440 - duration, origStartM + delta));
    newEndM = newStartM + duration;
    blockEl.style.left = `${(newStartM / 1440) * 100}%`;
    textSpan.textContent = `${minutesToTime(newStartM)}–${minutesToTime(newEndM, true)}`;
  };

  const onUp = async () => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
    if (!hasMoved) {
      openBlockModal(schedule.id, block);
      return;
    }
    const updatedBlocks = schedule.blocks.map((b) =>
      b.id === block.id
        ? { ...b, start_time: minutesToTime(newStartM), end_time: minutesToTime(newEndM, true) }
        : b
    );
    await saveBlocksForSchedule(schedule, updatedBlocks);
  };

  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

async function saveBlocksForSchedule(schedule, blocks) {
  try {
    await apiFetch(`api/schedules/${schedule.id}`, {
      method: "PUT",
      body: JSON.stringify({ blocks }),
    });
    await loadAll();
  } catch (err) {
    showToast(`Nepodařilo se uložit bločky: ${err.message}`, true);
    await loadAll();
  }
}

async function toggleScheduleEnabled(schedule, enabled) {
  try {
    await apiFetch(`api/schedules/${schedule.id}`, {
      method: "PUT",
      body: JSON.stringify({ enabled }),
    });
    showToast(enabled ? "Plán aktivován" : "Plán pozastaven");
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function toggleScheduleEnforce(schedule) {
  const nextVal = !schedule.enforce_state;
  try {
    await apiFetch(`api/schedules/${schedule.id}`, {
      method: "PUT",
      body: JSON.stringify({ enforce_state: nextVal }),
    });
    showToast(nextVal ? "🛡️ Hlídání stavu zapnuto" : "Hlídání stavu vypnuto");
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function deleteSchedule(schedule) {
  if (!confirm(`Opravdu smazat plán „${schedule.name}“?`)) return;
  try {
    await apiFetch(`api/schedules/${schedule.id}`, { method: "DELETE" });
    showToast("Plán smazán");
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function runTestAction(scheduleId, actionType) {
  try {
    const res = await apiFetch(`api/schedules/${scheduleId}/test?action_type=${actionType}`, {
      method: "POST",
    });
    showToast(res.entry.message, !res.entry.success);
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function startBoost(scheduleId, minutes = 60) {
  try {
    const res = await apiFetch(`api/schedules/${scheduleId}/boost?minutes=${minutes}`, {
      method: "POST",
    });
    showToast(res.entry.message, !res.entry.success);
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function cancelBoost(scheduleId) {
  try {
    await apiFetch(`api/schedules/${scheduleId}/boost`, { method: "DELETE" });
    showToast("Boost zrušen");
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function createTemplateSchedule(tplName) {
  const firstSwitch = state.entities.find((e) => e.domain === "switch")?.entity_id || "switch.bojler";
  const firstLight = state.entities.find((e) => e.domain === "light")?.entity_id || "light.obyvak";
  const firstTempSensor = state.tempSensors[0]?.entity_id || "sensor.teplota_obyvak";

  let payload;
  if (tplName === "boiler") {
    payload = {
      name: "Ohřev bojleru",
      entity_id: firstSwitch,
      enabled: true,
      blocks: [
        { label: "Ranní tarif", start_time: "05:00", end_time: "07:30", days: [0, 1, 2, 3, 4, 5, 6], color: "#f59e0b" },
        { label: "Odpolední ohřev", start_time: "13:00", end_time: "16:00", days: [0, 1, 2, 3, 4, 5, 6], color: "#f59e0b" },
      ],
    };
  } else if (tplName === "heating") {
    payload = {
      name: "Topení podle času a teploty",
      entity_id: firstSwitch,
      enabled: true,
      blocks: [
        {
          label: "Ranní komfort",
          start_time: "06:00",
          end_time: "09:00",
          days: [0, 1, 2, 3, 4],
          color: "#10b981",
          temp_rule: {
            enabled: true,
            sensor_entity_id: firstTempSensor,
            mode: "below",
            target_temp: 21.5,
            hysteresis: 0.5,
          },
        },
        {
          label: "Večerní komfort",
          start_time: "16:00",
          end_time: "22:00",
          days: [0, 1, 2, 3, 4, 5, 6],
          color: "#3b82f6",
          temp_rule: {
            enabled: true,
            sensor_entity_id: firstTempSensor,
            mode: "below",
            target_temp: 22.0,
            hysteresis: 0.5,
          },
        },
      ],
    };
  } else {
    payload = {
      name: "Noční světlo",
      entity_id: firstLight,
      enabled: true,
      blocks: [
        { label: "Přes půlnoc", start_time: "22:00", end_time: "05:30", days: [0, 1, 2, 3, 4, 5, 6], color: "#8b5cf6" },
      ],
    };
  }

  try {
    await apiFetch("api/schedules", { method: "POST", body: JSON.stringify(payload) });
    showToast("Šablona vytvořena");
    await loadAll();
  } catch (err) {
    showToast(err.message, true);
  }
}

/* Schedule Modal */
function populateEntitySelect(filterText = "", selectedId = "") {
  const select = document.getElementById("entitySelect");
  const q = filterText.trim().toLowerCase();
  const filtered = state.entities.filter(
    (e) =>
      !q ||
      e.entity_id.toLowerCase().includes(q) ||
      (e.friendly_name || "").toLowerCase().includes(q)
  );
  select.innerHTML = "";
  for (const e of filtered) {
    const opt = document.createElement("option");
    opt.value = e.entity_id;
    opt.textContent = `${e.friendly_name} (${e.entity_id}) [${e.state}]`;
    if (e.entity_id === selectedId) opt.selected = true;
    select.appendChild(opt);
  }
  if (!select.value && select.options.length) {
    select.options[0].selected = true;
  }
}

function renderScheduleModePickers(includeIds = [], excludeIds = []) {
  const incBox = document.getElementById("scheduleIncludeModes");
  const excBox = document.getElementById("scheduleExcludeModes");
  const incSet = new Set(includeIds || []);
  const excSet = new Set(excludeIds || []);

  const build = (box, selectedSet) => {
    box.innerHTML = "";
    if (!state.modes.length) {
      box.innerHTML = '<span class="field-hint">Zatím nejsou definované žádné režimy.</span>';
      return;
    }
    for (const m of state.modes) {
      const lbl = document.createElement("label");
      lbl.innerHTML = `
        <input type="checkbox" value="${escapeHtml(m.id)}" ${selectedSet.has(m.id) ? "checked" : ""} />
        <span>${escapeHtml(m.icon || "🏷️")} ${escapeHtml(m.name)}</span>
      `;
      box.appendChild(lbl);
    }
  };
  build(incBox, incSet);
  build(excBox, excSet);
}

function openScheduleModal(schedule = null) {
  document.getElementById("scheduleIdInput").value = schedule ? schedule.id : "";
  document.getElementById("scheduleModalTitle").textContent = schedule ? "Upravit plán" : "Nový časový plán";
  document.getElementById("scheduleNameInput").value = schedule ? schedule.name : "";
  document.getElementById("entitySearchInput").value = "";
  populateEntitySelect("", schedule ? schedule.entity_id : "");
  renderScheduleModePickers(schedule?.mode_ids || [], schedule?.exclude_mode_ids || []);
  document.getElementById("scheduleEnforceStateInput").checked = Boolean(schedule?.enforce_state);
  document.getElementById("scheduleModal").classList.remove("hidden");
}

function populateModeHaEntitySelect(selectedId = "") {
  const select = document.getElementById("modeHaEntitySelect");
  select.innerHTML = '<option value="">— Nepropojovat s HA entitou —</option>';
  for (const e of state.conditionEntities) {
    const opt = document.createElement("option");
    opt.value = e.entity_id;
    opt.textContent = `${e.friendly_name} (${e.entity_id}) [${e.state}]`;
    if (e.entity_id === selectedId) opt.selected = true;
    select.appendChild(opt);
  }
}

function updateModeDateUI() {
  const checked = document.getElementById("modeDateEnabledInput").checked;
  const fields = document.getElementById("modeDateFields");
  if (checked) fields.classList.remove("hidden");
  else fields.classList.add("hidden");
}

function openModeModal(mode = null) {
  document.getElementById("modeIdInput").value = mode ? mode.id : "";
  document.getElementById("modeModalTitle").textContent = mode ? `Upravit režim: ${mode.name}` : "Nový režim";
  document.getElementById("modeNameInput").value = mode ? mode.name : "";
  document.getElementById("modeIconInput").value = mode ? mode.icon || "🏷️" : "🏷️";
  document.getElementById("modeColorInput").value = mode ? mode.color || "#03a9f4" : "#03a9f4";
  document.getElementById("modeEnabledInput").checked = Boolean(mode?.enabled);

  const hasDate = Boolean(mode?.date_range?.enabled);
  document.getElementById("modeDateEnabledInput").checked = hasDate;
  const todayIso = new Date().toISOString().slice(0, 10);
  const normalizeDateForInput = (d) => {
    if (!d) return todayIso;
    if (d.length === 5) return `${new Date().getFullYear()}-${d}`;
    return d;
  };
  document.getElementById("modeDateStartInput").value = normalizeDateForInput(mode?.date_range?.start_date);
  document.getElementById("modeDateEndInput").value = normalizeDateForInput(mode?.date_range?.end_date);
  document.getElementById("modeDateRecurringInput").checked = Boolean(mode?.date_range?.recurring_yearly);
  updateModeDateUI();

  populateModeHaEntitySelect(mode?.ha_entity_id || "");
  document.getElementById("modeHaValueInput").value = mode?.ha_entity_value || "on";

  const delBtn = document.getElementById("deleteModeBtn");
  if (mode) delBtn.classList.remove("hidden");
  else delBtn.classList.add("hidden");

  document.getElementById("modeModal").classList.remove("hidden");
}

/* Block Modal */
function getFriendlyParamSpec(entityId) {
  const domain = (entityId || "").split(".")[0];
  if (domain === "light") {
    return { label: "Jas světla při zapnutí (%)", key: "brightness_pct", service: "turn_on", min: 5, max: 100, step: 5, def: 80, unit: "%" };
  }
  if (domain === "cover") {
    return { label: "Poloha žaluzií při začátku (%)", key: "position", service: "set_cover_position", min: 0, max: 100, step: 5, def: 100, unit: "%" };
  }
  if (domain === "climate") {
    return { label: "Cílová teplota termostatu (°C)", key: "temperature", service: "set_temperature", min: 10, max: 30, step: 0.5, def: 21.5, unit: "°C" };
  }
  if (domain === "fan") {
    return { label: "Rychlost ventilátoru (%)", key: "percentage", service: "turn_on", min: 10, max: 100, step: 10, def: 60, unit: "%" };
  }
  return null;
}

function updateSunModeUI() {
  const sMode = document.getElementById("blockStartModeSelect").value;
  const eMode = document.getElementById("blockEndModeSelect").value;
  const sInput = document.getElementById("blockStartInput");
  const eInput = document.getElementById("blockEndInput");
  const sOff = document.getElementById("blockStartOffsetWrap");
  const eOff = document.getElementById("blockEndOffsetWrap");

  if (sMode === "fixed") {
    sInput.classList.remove("hidden");
    sInput.required = true;
    sOff.classList.add("hidden");
  } else {
    sInput.classList.add("hidden");
    sInput.required = false;
    sOff.classList.remove("hidden");
  }

  if (eMode === "fixed") {
    eInput.classList.remove("hidden");
    eInput.required = true;
    eOff.classList.add("hidden");
  } else {
    eInput.classList.add("hidden");
    eInput.required = false;
    eOff.classList.remove("hidden");
  }
  updateOvernightHint();
}

function updateOvernightHint() {
  const sMode = document.getElementById("blockStartModeSelect").value;
  const eMode = document.getElementById("blockEndModeSelect").value;
  const sOff = Number(document.getElementById("blockStartOffsetInput").value) || 0;
  const eOff = Number(document.getElementById("blockEndOffsetInput").value) || 0;
  const s = document.getElementById("blockStartInput").value || "08:00";
  const e = document.getElementById("blockEndInput").value || "12:00";
  const hint = document.getElementById("overnightHint");

  const { startM, endM } = resolveBlockTimes({
    start_mode: sMode,
    start_time: s,
    start_offset: sOff,
    end_mode: eMode,
    end_time: e,
    end_offset: eOff,
  });

  if (startM === endM) {
    hint.textContent = "Čas začátku a konce nemůže být stejný.";
  } else if (endM < startM) {
    hint.textContent = `🌙 Přechod přes půlnoc: zapne se v ${minutesToTime(startM)} a vypne následující den v ${minutesToTime(endM, true)}.`;
  } else {
    hint.textContent = `Dnes odpovídá intervalu ${minutesToTime(startM)} – ${minutesToTime(endM, true)}.`;
  }
}

function populateConditionEntitySelect(selectedId = "") {
  const select = document.getElementById("blockConditionEntitySelect");
  select.innerHTML = "";
  if (!state.conditionEntities.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "Žádná vhodná entita nenalezena";
    select.appendChild(opt);
    return;
  }
  for (const e of state.conditionEntities) {
    const opt = document.createElement("option");
    opt.value = e.entity_id;
    opt.textContent = `${e.friendly_name} (${e.entity_id}) [${e.state}]`;
    if (e.entity_id === selectedId) opt.selected = true;
    select.appendChild(opt);
  }
  if (!select.value && select.options.length) {
    select.options[0].selected = true;
  }
}

function updateConditionRuleUI() {
  const enabled = document.getElementById("blockConditionEnabledInput").checked;
  const box = document.getElementById("conditionRuleSection");
  if (enabled) box.classList.remove("hidden");
  else box.classList.add("hidden");
}

function updateFriendlyParamUI(scheduleEntityId) {
  const spec = getFriendlyParamSpec(scheduleEntityId);
  const box = document.getElementById("friendlyParamsSection");
  if (!spec) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const range = document.getElementById("friendlyParamRange");
  const valText = document.getElementById("friendlyParamValueText");
  const enabled = document.getElementById("friendlyParamEnabledInput").checked;
  range.disabled = !enabled;
  valText.textContent = enabled ? `${range.value} ${spec.unit}` : "výchozí";
}

function populateTempSensorSelect(selectedId = "") {
  const select = document.getElementById("blockTempSensorSelect");
  select.innerHTML = "";
  if (!state.tempSensors.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "Nenalezen žádný teplotní senzor v HA";
    select.appendChild(opt);
    return;
  }
  for (const s of state.tempSensors) {
    const opt = document.createElement("option");
    opt.value = s.entity_id;
    const tText = s.current_temp != null ? ` • ${s.current_temp} ${s.unit}` : "";
    opt.textContent = `${s.friendly_name} (${s.entity_id})${tText}`;
    if (s.entity_id === selectedId) opt.selected = true;
    select.appendChild(opt);
  }
  if (!select.value && select.options.length) {
    select.options[0].selected = true;
  }
}

function updateTempRuleUI() {
  const enabled = document.getElementById("blockTempEnabledInput").checked;
  const box = document.getElementById("tempRuleSection");
  if (enabled) box.classList.remove("hidden");
  else box.classList.add("hidden");

  const tempMode = document.getElementById("blockTempModeSelect").value;
  const target = Number(document.getElementById("blockTempTargetInput").value);
  const hyst = Number(document.getElementById("blockTempHysteresisInput").value) || 0;
  const hint = document.getElementById("tempRuleHint");
  if (Number.isNaN(target)) {
    hint.textContent = "";
    return;
  }
  if (tempMode === "below") {
    const offAt = (target + hyst).toFixed(1);
    hint.textContent = `V tomto časovém okně sepne při poklesu pod ${target.toFixed(1)} °C a vypne po ohřátí na ${offAt} °C.`;
  } else {
    const offAt = (target - hyst).toFixed(1);
    hint.textContent = `V tomto časovém okně sepne při překročení ${target.toFixed(1)} °C a vypne po ochlazení na ${offAt} °C.`;
  }
}

function populateSolarSelects(
  selectedBatt = "",
  selectedPower = "",
  selectedWeather = "",
  selectedVoltage = ""
) {
  const battSel = document.getElementById("blockSolarBatterySelect");
  battSel.innerHTML = '<option value="">— Bez kontroly baterie (jen výkon FVE) —</option>';
  for (const s of state.solarBatterySensors) {
    const opt = document.createElement("option");
    opt.value = s.entity_id;
    const vText = s.value != null ? ` • ${s.value} ${s.unit}` : "";
    opt.textContent = `${s.friendly_name} (${s.entity_id})${vText}`;
    if (s.entity_id === selectedBatt) opt.selected = true;
    battSel.appendChild(opt);
  }

  const pwrSel = document.getElementById("blockSolarPowerSelect");
  pwrSel.innerHTML = '<option value="">— Bez senzoru výkonu (čistě podle % baterie) —</option>';
  for (const s of state.solarPowerSensors) {
    const opt = document.createElement("option");
    opt.value = s.entity_id;
    const vText = s.value != null ? ` • ${s.value} ${s.unit}` : "";
    opt.textContent = `${s.friendly_name} (${s.entity_id})${vText}`;
    if (s.entity_id === selectedPower) opt.selected = true;
    pwrSel.appendChild(opt);
  }

  const voltSel = document.getElementById("blockSolarVoltageSelect");
  voltSel.innerHTML = '<option value="">— Nekontrolovat napětí panelů —</option>';
  for (const s of state.solarVoltageSensors) {
    const opt = document.createElement("option");
    opt.value = s.entity_id;
    const vText = s.value != null ? ` • ${s.value} ${s.unit}` : "";
    opt.textContent = `${s.friendly_name} (${s.entity_id})${vText}`;
    if (s.entity_id === selectedVoltage) opt.selected = true;
    voltSel.appendChild(opt);
  }

  const weatherSel = document.getElementById("blockSolarWeatherSelect");
  weatherSel.innerHTML = '<option value="">— Nekontrolovat předpověď počasí —</option>';
  for (const w of state.weatherEntities) {
    const opt = document.createElement("option");
    opt.value = w.entity_id;
    opt.textContent = `${w.friendly_name} (${w.entity_id}) [${w.state}]`;
    if (w.entity_id === selectedWeather) opt.selected = true;
    weatherSel.appendChild(opt);
  }
}

function updateSolarRuleUI() {
  const enabled = document.getElementById("blockSolarEnabledInput").checked;
  const box = document.getElementById("solarRuleSection");
  if (enabled) box.classList.remove("hidden");
  else box.classList.add("hidden");

  const probeEnabled = document.getElementById("blockSolarProbeInput").checked;
  const probeFields = document.getElementById("solarProbeFields");
  if (probeEnabled) probeFields.classList.remove("hidden");
  else probeFields.classList.add("hidden");

  const hasBatt = Boolean(document.getElementById("blockSolarBatterySelect").value);
  const hasPower = Boolean(document.getElementById("blockSolarPowerSelect").value);
  const hasWeather = Boolean(document.getElementById("blockSolarWeatherSelect").value);
  const bOn = document.getElementById("blockSolarBattOnInput").value;
  const bOff = document.getElementById("blockSolarBattOffInput").value;
  const pOn = document.getElementById("blockSolarPowerOnInput").value;
  const pOff = document.getElementById("blockSolarPowerOffInput").value;
  const delay = document.getElementById("blockSolarDelayInput").value;
  const pDur = document.getElementById("blockSolarProbeDurationInput").value;
  const pInt = document.getElementById("blockSolarProbeIntervalInput").value;
  const hint = document.getElementById("solarRuleHint");

  if (probeEnabled && hasPower) {
    const weatherPart = hasWeather ? " a počasí hlásí slunce" : "";
    hint.textContent = `Bezpřetokový test: při baterii ≥ ${bOn}%${weatherPart} na ${pDur}s zkusmo sepne. Pokud výkon vyskočí ≥ ${pOn} W, poběží dál; jinak vypne a zkusí znovu za ${pInt} min.`;
  } else if (hasBatt && !hasPower) {
    hint.textContent = `Čistě podle baterie: sepne při baterii ≥ ${bOn}%, vypne pod ${bOff}% (prodleva ${delay} min).`;
  } else {
    const battPart = hasBatt ? `baterie ≥ ${bOn}% a ` : "";
    const battOffPart = hasBatt ? `baterie < ${bOff}% nebo ` : "";
    hint.textContent = `Sepne když ${battPart}výkon ≥ ${pOn} W. Vypne když ${battOffPart}výkon < ${pOff} W po dobu ${delay} min.`;
  }
}

function openBlockModal(scheduleId, block = null) {
  const schedule = state.schedules.find((s) => s.id === scheduleId);
  document.getElementById("blockScheduleIdInput").value = scheduleId;
  document.getElementById("blockIdInput").value = block ? block.id : "";
  document.getElementById("blockModalTitle").textContent = block ? "Upravit časový bloček" : "Nový časový bloček";

  document.getElementById("blockStartModeSelect").value = block?.start_mode || "fixed";
  document.getElementById("blockStartOffsetInput").value = block?.start_offset ?? 0;
  document.getElementById("blockEndModeSelect").value = block?.end_mode || "fixed";
  document.getElementById("blockEndOffsetInput").value = block?.end_offset ?? 0;
  document.getElementById("blockStartInput").value = block ? block.start_time : "08:00";
  document.getElementById("blockEndInput").value = block && block.end_time !== "24:00" ? block.end_time : block ? "23:59" : "12:00";
  document.getElementById("blockLabelInput").value = block ? block.label || "" : "";
  document.getElementById("blockColorInput").value = block ? block.color || "#3b82f6" : "#3b82f6";
  document.getElementById("blockEnabledInput").checked = block ? block.enabled !== false : true;

  const activeDays = new Set(block ? block.days : [0, 1, 2, 3, 4, 5, 6]);
  document.querySelectorAll('#blockDaysPicker input[type="checkbox"]').forEach((cb) => {
    cb.checked = activeDays.has(Number(cb.value));
  });

  const hasTemp = Boolean(block?.temp_rule?.enabled);
  document.getElementById("blockTempEnabledInput").checked = hasTemp;
  populateTempSensorSelect(block?.temp_rule?.sensor_entity_id || "");
  document.getElementById("blockTempModeSelect").value = block?.temp_rule?.mode || "below";
  document.getElementById("blockTempTargetInput").value =
    block?.temp_rule?.target_temp != null ? block.temp_rule.target_temp : 21.5;
  document.getElementById("blockTempHysteresisInput").value =
    block?.temp_rule?.hysteresis != null ? block.temp_rule.hysteresis : 0.5;
  updateTempRuleUI();

  const hasSolar = Boolean(block?.solar_rule?.enabled);
  document.getElementById("blockSolarEnabledInput").checked = hasSolar;
  populateSolarSelects(
    block?.solar_rule?.battery_entity_id || "",
    block?.solar_rule?.power_entity_id || "",
    block?.solar_rule?.weather_entity_id || "",
    block?.solar_rule?.voltage_entity_id || ""
  );
  document.getElementById("blockSolarBattOnInput").value = block?.solar_rule?.battery_on_pct ?? 95;
  document.getElementById("blockSolarBattOffInput").value = block?.solar_rule?.battery_off_pct ?? 85;
  document.getElementById("blockSolarPowerOnInput").value = block?.solar_rule?.power_on_w ?? 2000;
  document.getElementById("blockSolarPowerOffInput").value = block?.solar_rule?.power_off_w ?? 800;
  document.getElementById("blockSolarInvertInput").checked = Boolean(block?.solar_rule?.invert_power);
  document.getElementById("blockSolarDelayInput").value = block?.solar_rule?.off_delay_minutes ?? 3;
  document.getElementById("blockSolarProbeInput").checked = Boolean(block?.solar_rule?.probe_mode);
  document.getElementById("blockSolarProbeDurationInput").value = block?.solar_rule?.probe_duration_seconds ?? 60;
  document.getElementById("blockSolarProbeIntervalInput").value = block?.solar_rule?.probe_interval_minutes ?? 20;
  document.getElementById("blockSolarPartlyCloudyInput").checked =
    block?.solar_rule?.weather_allow_partlycloudy !== false;
  document.getElementById("blockSolarVoltageMinInput").value = block?.solar_rule?.voltage_min_v ?? 250;
  updateSolarRuleUI();

  const hasCond = Boolean(block?.condition_rule?.enabled);
  document.getElementById("blockConditionEnabledInput").checked = hasCond;
  populateConditionEntitySelect(block?.condition_rule?.entity_id || "");
  document.getElementById("blockConditionOpSelect").value = block?.condition_rule?.operator || "eq";
  document.getElementById("blockConditionValueInput").value = block?.condition_rule?.value || "on";
  updateConditionRuleUI();

  const spec = getFriendlyParamSpec(schedule?.entity_id || "");
  const range = document.getElementById("friendlyParamRange");
  const friendlyEnabled = document.getElementById("friendlyParamEnabledInput");
  if (spec) {
    document.getElementById("friendlyParamLabel").textContent = spec.label;
    range.min = spec.min;
    range.max = spec.max;
    range.step = spec.step;
    const existingVal = block?.on_start?.data?.[spec.key];
    friendlyEnabled.checked = existingVal != null;
    range.value = existingVal != null ? existingVal : spec.def;
  } else {
    friendlyEnabled.checked = false;
  }
  updateFriendlyParamUI(schedule?.entity_id || "");

  document.getElementById("blockStartServiceInput").value = block?.on_start?.service || "";
  document.getElementById("blockStartDataInput").value =
    block?.on_start?.data && Object.keys(block.on_start.data).length
      ? JSON.stringify(block.on_start.data)
      : "";
  document.getElementById("blockEndServiceInput").value = block?.on_end?.service || "";
  document.getElementById("blockEndDataInput").value =
    block?.on_end?.data && Object.keys(block.on_end.data).length
      ? JSON.stringify(block.on_end.data)
      : "";

  const delBtn = document.getElementById("deleteBlockBtn");
  const dupBtn = document.getElementById("duplicateBlockBtn");
  if (block) {
    delBtn.classList.remove("hidden");
    dupBtn.classList.remove("hidden");
  } else {
    delBtn.classList.add("hidden");
    dupBtn.classList.add("hidden");
  }

  updateSunModeUI();
  document.getElementById("blockModal").classList.remove("hidden");
}

async function openYamlModal(scheduleId, name) {
  try {
    const yamlText = await apiFetch(`api/schedules/${scheduleId}/yaml`);
    document.getElementById("yamlModalTitle").textContent = `YAML: ${name}`;
    document.getElementById("yamlCodeBox").textContent = yamlText;
    document.getElementById("yamlModal").classList.remove("hidden");
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderLogs() {
  const container = document.getElementById("logsList");
  if (!state.logs.length) {
    container.innerHTML = `<div class="empty-state"><p>Zatím neproběhla žádná automatická ani testovací akce.</p></div>`;
    return;
  }
  container.innerHTML = "";
  for (const log of state.logs) {
    const row = document.createElement("div");
    row.className = `log-row ${log.success ? "" : "log-fail"}`;
    const dt = new Date(log.timestamp).toLocaleString("cs-CZ");
    row.innerHTML = `
      <div>
        <strong>${escapeHtml(log.schedule_name)}</strong>
        <span class="badge">${escapeHtml(log.entity_id)}</span>
        <span class="badge">${escapeHtml(log.event)}</span>
      </div>
      <div>${escapeHtml(log.message)}</div>
      <div class="block-days">${escapeHtml(dt)}</div>
    `;
    container.appendChild(row);
  }
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function initEventListeners() {
  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "logs") loadLogs();
    });
  });

  // Day filter
  document.querySelectorAll("#dayFilter .day-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("#dayFilter .day-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.selectedDay = chip.dataset.day;
      renderSchedules();
    });
  });

  document.getElementById("newScheduleBtn").addEventListener("click", () => openScheduleModal());
  document.getElementById("newModeBtn").addEventListener("click", () => openModeModal());
  document.getElementById("refreshLogsBtn").addEventListener("click", loadLogs);

  document.getElementById("zoomToggleBtn").addEventListener("click", (ev) => {
    state.zoomed = !state.zoomed;
    ev.target.textContent = state.zoomed ? "🔍 Zoom 1×" : "🔍 Zoom 2×";
    renderSchedules();
  });

  document.getElementById("modeDateEnabledInput").addEventListener("change", updateModeDateUI);

  document.getElementById("entitySearchInput").addEventListener("input", (ev) => {
    populateEntitySelect(ev.target.value, document.getElementById("entitySelect").value);
  });

  // Close modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.closeModal).classList.add("hidden");
    });
  });

  // Schedule form submit
  document.getElementById("scheduleForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const id = document.getElementById("scheduleIdInput").value;
    const name = document.getElementById("scheduleNameInput").value.trim();
    const entity_id = document.getElementById("entitySelect").value;
    if (!name || !entity_id) return;

    const mode_ids = Array.from(
      document.querySelectorAll("#scheduleIncludeModes input:checked")
    ).map((el) => el.value);
    const exclude_mode_ids = Array.from(
      document.querySelectorAll("#scheduleExcludeModes input:checked")
    ).map((el) => el.value);
    const enforce_state = document.getElementById("scheduleEnforceStateInput").checked;

    try {
      if (id) {
        await apiFetch(`api/schedules/${id}`, {
          method: "PUT",
          body: JSON.stringify({ name, entity_id, mode_ids, exclude_mode_ids, enforce_state }),
        });
        showToast("Plán upraven");
      } else {
        await apiFetch("api/schedules", {
          method: "POST",
          body: JSON.stringify({
            name,
            entity_id,
            enabled: true,
            enforce_state,
            blocks: [],
            mode_ids,
            exclude_mode_ids,
          }),
        });
        showToast("Plán vytvořen — teď přidej časové bločky");
      }
      document.getElementById("scheduleModal").classList.add("hidden");
      await loadAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Mode form submit
  document.getElementById("modeForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const id = document.getElementById("modeIdInput").value;
    const name = document.getElementById("modeNameInput").value.trim();
    if (!name) return;

    const dateEnabled = document.getElementById("modeDateEnabledInput").checked;
    let date_range = null;
    if (dateEnabled) {
      const start_date = document.getElementById("modeDateStartInput").value;
      const end_date = document.getElementById("modeDateEndInput").value;
      if (!start_date || !end_date) {
        showToast("Vyplň datum Od i Do", true);
        return;
      }
      date_range = {
        enabled: true,
        start_date,
        end_date,
        recurring_yearly: document.getElementById("modeDateRecurringInput").checked,
      };
    }

    const haEntity = document.getElementById("modeHaEntitySelect").value || null;
    const payload = {
      name,
      icon: document.getElementById("modeIconInput").value.trim() || "🏷️",
      color: document.getElementById("modeColorInput").value,
      enabled: document.getElementById("modeEnabledInput").checked,
      date_range,
      ha_entity_id: haEntity,
      ha_entity_value: document.getElementById("modeHaValueInput").value.trim() || "on",
    };

    try {
      if (id) {
        await apiFetch(`api/modes/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        showToast("Režim upraven");
      } else {
        await apiFetch("api/modes", { method: "POST", body: JSON.stringify(payload) });
        showToast("Režim vytvořen");
      }
      document.getElementById("modeModal").classList.add("hidden");
      await loadAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("deleteModeBtn").addEventListener("click", async () => {
    const id = document.getElementById("modeIdInput").value;
    if (!id || !confirm("Opravdu smazat tento režim?")) return;
    try {
      await apiFetch(`api/modes/${id}`, { method: "DELETE" });
      document.getElementById("modeModal").classList.add("hidden");
      showToast("Režim smazán");
      await loadAll();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Block modal helpers
  document.getElementById("blockStartInput").addEventListener("input", updateOvernightHint);
  document.getElementById("blockEndInput").addEventListener("input", updateOvernightHint);
  document.getElementById("blockStartModeSelect").addEventListener("change", updateSunModeUI);
  document.getElementById("blockEndModeSelect").addEventListener("change", updateSunModeUI);
  document.getElementById("blockStartOffsetInput").addEventListener("input", updateOvernightHint);
  document.getElementById("blockEndOffsetInput").addEventListener("input", updateOvernightHint);

  document.getElementById("blockConditionEnabledInput").addEventListener("change", updateConditionRuleUI);
  document.querySelectorAll("#conditionValueChips [data-cond-val]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("blockConditionValueInput").value = btn.dataset.condVal;
    });
  });

  document.getElementById("friendlyParamEnabledInput").addEventListener("change", () => {
    const s = state.schedules.find(
      (item) => item.id === document.getElementById("blockScheduleIdInput").value
    );
    updateFriendlyParamUI(s?.entity_id || "");
  });
  document.getElementById("friendlyParamRange").addEventListener("input", () => {
    const s = state.schedules.find(
      (item) => item.id === document.getElementById("blockScheduleIdInput").value
    );
    updateFriendlyParamUI(s?.entity_id || "");
  });

  document.getElementById("blockTempEnabledInput").addEventListener("change", updateTempRuleUI);
  document.getElementById("blockTempModeSelect").addEventListener("change", updateTempRuleUI);
  document.getElementById("blockTempTargetInput").addEventListener("input", updateTempRuleUI);
  document.getElementById("blockTempHysteresisInput").addEventListener("input", updateTempRuleUI);

  document.getElementById("blockSolarEnabledInput").addEventListener("change", updateSolarRuleUI);
  document.getElementById("blockSolarBatterySelect").addEventListener("change", updateSolarRuleUI);
  document.getElementById("blockSolarPowerSelect").addEventListener("change", updateSolarRuleUI);
  document.getElementById("blockSolarWeatherSelect").addEventListener("change", updateSolarRuleUI);
  document.getElementById("blockSolarProbeInput").addEventListener("change", updateSolarRuleUI);
  document.getElementById("blockSolarProbeDurationInput").addEventListener("input", updateSolarRuleUI);
  document.getElementById("blockSolarProbeIntervalInput").addEventListener("input", updateSolarRuleUI);
  document.getElementById("blockSolarBattOnInput").addEventListener("input", updateSolarRuleUI);
  document.getElementById("blockSolarBattOffInput").addEventListener("input", updateSolarRuleUI);
  document.getElementById("blockSolarPowerOnInput").addEventListener("input", updateSolarRuleUI);
  document.getElementById("blockSolarPowerOffInput").addEventListener("input", updateSolarRuleUI);
  document.getElementById("blockSolarDelayInput").addEventListener("input", updateSolarRuleUI);

  // Demo temperature simulator controls
  const applyDemoTemp = async (newTemp) => {
    const entityId = document.getElementById("demoSensorSelect").value;
    if (!entityId || Number.isNaN(newTemp)) return;
    try {
      const res = await apiFetch("api/demo/temperature", {
        method: "POST",
        body: JSON.stringify({ entity_id: entityId, temperature: newTemp }),
      });
      if (res.events?.length) {
        showToast(res.events[0].message, !res.events[0].success);
      } else {
        showToast(`Teplota nastavena na ${newTemp.toFixed(1)} °C`);
      }
      await loadAll();
    } catch (err) {
      showToast(err.message, true);
    }
  };
  document.getElementById("demoSensorSelect").addEventListener("change", (ev) => {
    const s = state.tempSensors.find((item) => item.entity_id === ev.target.value);
    if (s && s.current_temp != null) {
      document.getElementById("demoTempInput").value = s.current_temp;
    }
  });
  document.getElementById("demoTempMinusBtn").addEventListener("click", () => {
    const val = Number(document.getElementById("demoTempInput").value) - 1;
    document.getElementById("demoTempInput").value = val.toFixed(1);
    applyDemoTemp(val);
  });
  document.getElementById("demoTempPlusBtn").addEventListener("click", () => {
    const val = Number(document.getElementById("demoTempInput").value) + 1;
    document.getElementById("demoTempInput").value = val.toFixed(1);
    applyDemoTemp(val);
  });
  document.getElementById("demoTempApplyBtn").addEventListener("click", () => {
    applyDemoTemp(Number(document.getElementById("demoTempInput").value));
  });

  document.querySelectorAll(".quick-presets .preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("blockStartModeSelect").value = "fixed";
      document.getElementById("blockEndModeSelect").value = "fixed";
      document.getElementById("blockStartInput").value = btn.dataset.start;
      document.getElementById("blockEndInput").value = btn.dataset.end;
      updateSunModeUI();
    });
  });

  document.querySelectorAll(".day-presets .preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = new Set(btn.dataset.days.split(",").map(Number));
      document.querySelectorAll('#blockDaysPicker input[type="checkbox"]').forEach((cb) => {
        cb.checked = target.has(Number(cb.value));
      });
    });
  });

  document.querySelectorAll(".color-swatch").forEach((sw) => {
    sw.addEventListener("click", () => {
      document.getElementById("blockColorInput").value = sw.dataset.color;
    });
  });

  document.getElementById("blockForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const scheduleId = document.getElementById("blockScheduleIdInput").value;
    const blockId = document.getElementById("blockIdInput").value;
    const schedule = state.schedules.find((s) => s.id === scheduleId);
    if (!schedule) return;

    const days = Array.from(document.querySelectorAll('#blockDaysPicker input:checked')).map((c) =>
      Number(c.value)
    );
    if (!days.length) {
      showToast("Vyber alespoň jeden den v týdnu", true);
      return;
    }

    const startMode = document.getElementById("blockStartModeSelect").value;
    const endMode = document.getElementById("blockEndModeSelect").value;
    const startOffset = Number(document.getElementById("blockStartOffsetInput").value) || 0;
    const endOffset = Number(document.getElementById("blockEndOffsetInput").value) || 0;
    const startTime = document.getElementById("blockStartInput").value || "08:00";
    const endTime = document.getElementById("blockEndInput").value || "12:00";
    if (startMode === "fixed" && endMode === "fixed" && startTime === endTime) {
      showToast("Čas začátku a konce nemůže být stejný", true);
      return;
    }

    let on_start = null;
    const startSvc = document.getElementById("blockStartServiceInput").value.trim();
    const startDataRaw = document.getElementById("blockStartDataInput").value.trim();
    if (startSvc || startDataRaw) {
      try {
        on_start = {
          service: startSvc || "turn_on",
          data: startDataRaw ? JSON.parse(startDataRaw) : {},
        };
      } catch {
        showToast("Neplatný JSON v parametrech začátku", true);
        return;
      }
    } else {
      const spec = getFriendlyParamSpec(schedule.entity_id);
      if (spec && document.getElementById("friendlyParamEnabledInput").checked) {
        on_start = {
          service: spec.service,
          data: { [spec.key]: Number(document.getElementById("friendlyParamRange").value) },
        };
      }
    }

    let on_end = null;
    const endSvc = document.getElementById("blockEndServiceInput").value.trim();
    const endDataRaw = document.getElementById("blockEndDataInput").value.trim();
    if (endSvc || endDataRaw) {
      try {
        on_end = {
          service: endSvc || "turn_off",
          data: endDataRaw ? JSON.parse(endDataRaw) : {},
        };
      } catch {
        showToast("Neplatný JSON v parametrech konce", true);
        return;
      }
    }

    let temp_rule = null;
    if (document.getElementById("blockTempEnabledInput").checked) {
      const sensorId = document.getElementById("blockTempSensorSelect").value;
      const targetTemp = Number(document.getElementById("blockTempTargetInput").value);
      const hysteresis = Number(document.getElementById("blockTempHysteresisInput").value);
      if (!sensorId) {
        showToast("Vyber teplotní senzor", true);
        return;
      }
      if (Number.isNaN(targetTemp)) {
        showToast("Zadej platnou cílovou teplotu", true);
        return;
      }
      temp_rule = {
        enabled: true,
        sensor_entity_id: sensorId,
        mode: document.getElementById("blockTempModeSelect").value,
        target_temp: targetTemp,
        hysteresis: Number.isNaN(hysteresis) ? 0.5 : hysteresis,
      };
    }

    let solar_rule = null;
    if (document.getElementById("blockSolarEnabledInput").checked) {
      const battId = document.getElementById("blockSolarBatterySelect").value || null;
      const powerId = document.getElementById("blockSolarPowerSelect").value || null;
      const voltId = document.getElementById("blockSolarVoltageSelect").value || null;
      if (!battId && !powerId && !voltId) {
        showToast("Vyber alespoň senzor baterie, výkonu nebo napětí FVE", true);
        return;
      }
      solar_rule = {
        enabled: true,
        battery_entity_id: battId,
        battery_on_pct: Number(document.getElementById("blockSolarBattOnInput").value) || 95,
        battery_off_pct: Number(document.getElementById("blockSolarBattOffInput").value) || 85,
        power_entity_id: powerId,
        power_on_w: Number(document.getElementById("blockSolarPowerOnInput").value) || 2000,
        power_off_w: Number(document.getElementById("blockSolarPowerOffInput").value) || 800,
        invert_power: document.getElementById("blockSolarInvertInput").checked,
        off_delay_minutes: Math.max(0, Number(document.getElementById("blockSolarDelayInput").value) || 0),
        probe_mode: document.getElementById("blockSolarProbeInput").checked,
        probe_duration_seconds: Math.max(
          15,
          Number(document.getElementById("blockSolarProbeDurationInput").value) || 60
        ),
        probe_interval_minutes: Math.max(
          5,
          Number(document.getElementById("blockSolarProbeIntervalInput").value) || 20
        ),
        weather_entity_id: document.getElementById("blockSolarWeatherSelect").value || null,
        weather_allow_partlycloudy: document.getElementById("blockSolarPartlyCloudyInput").checked,
        voltage_entity_id: voltId,
        voltage_min_v: Number(document.getElementById("blockSolarVoltageMinInput").value) || 250,
      };
    }

    let condition_rule = null;
    if (document.getElementById("blockConditionEnabledInput").checked) {
      const condEntity = document.getElementById("blockConditionEntitySelect").value;
      const condOp = document.getElementById("blockConditionOpSelect").value;
      const condVal = document.getElementById("blockConditionValueInput").value.trim();
      if (!condEntity || !condVal) {
        showToast("Vyplň entitu a hodnotu podmínky", true);
        return;
      }
      condition_rule = {
        enabled: true,
        entity_id: condEntity,
        operator: condOp,
        value: condVal,
      };
    }

    const newBlockData = {
      start_time: startTime,
      end_time: endTime,
      start_mode: startMode,
      start_offset: startOffset,
      end_mode: endMode,
      end_offset: endOffset,
      days,
      label: document.getElementById("blockLabelInput").value.trim(),
      color: document.getElementById("blockColorInput").value,
      enabled: document.getElementById("blockEnabledInput").checked,
      temp_rule,
      solar_rule,
      condition_rule,
      on_start,
      on_end,
    };

    const nextBlocks = blockId
      ? schedule.blocks.map((b) => (b.id === blockId ? { ...b, ...newBlockData } : b))
      : [...schedule.blocks, newBlockData];

    document.getElementById("blockModal").classList.add("hidden");
    await saveBlocksForSchedule(schedule, nextBlocks);
    showToast("Časový bloček uložen");
  });

  document.getElementById("duplicateBlockBtn").addEventListener("click", async () => {
    const scheduleId = document.getElementById("blockScheduleIdInput").value;
    const blockId = document.getElementById("blockIdInput").value;
    const schedule = state.schedules.find((s) => s.id === scheduleId);
    const source = schedule?.blocks.find((b) => b.id === blockId);
    if (!schedule || !source) return;

    const copy = {
      ...source,
      id: undefined,
      label: source.label ? `${source.label} (kopie)` : "Kopie",
    };
    delete copy.id;
    document.getElementById("blockModal").classList.add("hidden");
    await saveBlocksForSchedule(schedule, [...schedule.blocks, copy]);
    showToast("Bloček zduplikován");
  });

  document.getElementById("deleteBlockBtn").addEventListener("click", async () => {
    const scheduleId = document.getElementById("blockScheduleIdInput").value;
    const blockId = document.getElementById("blockIdInput").value;
    const schedule = state.schedules.find((s) => s.id === scheduleId);
    if (!schedule || !blockId) return;

    const nextBlocks = schedule.blocks.filter((b) => b.id !== blockId);
    document.getElementById("blockModal").classList.add("hidden");
    await saveBlocksForSchedule(schedule, nextBlocks);
    showToast("Bloček smazán");
  });

  document.getElementById("copyYamlBtn").addEventListener("click", async () => {
    const text = document.getElementById("yamlCodeBox").textContent;
    try {
      await navigator.clipboard.writeText(text);
      showToast("YAML zkopírován do schránky");
    } catch {
      showToast("Zkopíruj YAML ručně (schránka není dostupná)", true);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  initEventListeners();
  loadAll();
  setInterval(loadAll, 20000);
});
