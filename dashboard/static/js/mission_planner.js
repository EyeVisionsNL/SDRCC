(() => {
    const state = {busy: false, timer: null, formDirty: false, sstvEventDirty: false, queueRequest: 0, eventRequest: 0};

    const byId = (id) => document.getElementById(id);
    const escapeHtml = (value) => String(value ?? "-")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#039;");

    function setText(id, value) {
        const node = byId(id);
        if (node) node.textContent = value;
    }

    function modeLabel(mode) {
        const value = String(mode || "").toLowerCase();
        return value === "robot36" ? "Robot 36" : value === "pd120" ? "PD120" : "";
    }

    function issMissionLabel(item) {
        if (item.mission_type === "iss_sstv") {
            const mode = modeLabel(item.sstv_mode) || modeLabel(
                String(item.decoder || "").replace(/ SSTV$/i, "")
            );
            return mode ? `ISS SSTV · ${mode}` : "ISS SSTV";
        }
        return item.mission_type === "iss_voice" ? "ISS Voice · NFM" : null;
    }

    function frequencyLabel(hz) {
        const value = Number(hz);
        if (!Number.isFinite(value) || value <= 0) return "—";
        return `${(value / 1000000).toFixed(6).replace(/(\.\d{3}\d*?)0+$/, "$1")} MHz`;
    }

    function renderIssNext(queue, available = true) {
        if (!byId("iss-reception-next-title")) return;
        const iss = queue.filter(item => issMissionLabel(item));
        const active = iss.find(item => item.decision_class === "active");
        const future = iss.filter(item => !item.skipped && !item.blocked_by
            && item.automation_eligible && item.execution_enabled
            && ["target", "eligible"].includes(item.decision_class)
            && Number(item.end_epoch) > Date.now() / 1000)
            .sort((a, b) => Number(a.start_epoch) - Number(b.start_epoch));
        const next = active || future.find(item => item.status === "TARGET") || future[0];
        setText("iss-reception-next-title", active ? "Active ISS mission" : "Next ISS pass");
        setText("iss-reception-next-badge", next ? issMissionLabel(next) : (available ? "NO ISS PASS" : "PLAN UNAVAILABLE"));
        setText("iss-reception-next-frequency", next ? frequencyLabel(next.frequency) : "—");
        setText("iss-reception-next-detail", next
            ? `${issMissionLabel(next)} · ${formatDateTime(next.start)} → ${formatTime(next.end)} · ${active ? "ACTIVE" : "PLANNED"}`
            : available ? "No executable ISS pass in the next 48 hours." : "Mission Planner unavailable; frequency not confirmed.");
    }

    function renderIssEvent(payload) {
        const settings = payload?.settings;
        if (!settings) {
            setText("iss-reception-sstv-frequency", "Unavailable");
            setText("iss-reception-event-detail", "SSTV event settings unavailable.");
            return;
        }
        setText("iss-reception-sstv-frequency", frequencyLabel(settings.frequency_hz));
        const status = String(payload.event_status || "unknown").toUpperCase();
        const mode = modeLabel(settings.mode) || "Unknown mode";
        const start = new Date(settings.start_utc).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
        const end = new Date(settings.end_utc).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
        setText("iss-reception-event-detail", `SSTV event · ${status} · ${mode}${settings.enabled ? ` · ${start} – ${end}` : ""}${payload.decoder?.available === false ? " · Decoder unavailable" : ""}`);
    }

    function setMessage(message, isError = false) {
        const node = byId("mission-planner-message");
        if (!node) return;
        node.textContent = message;
        node.classList.toggle("error-text", isError);
    }

    function formatDateTime(value) {
        if (!value) return "-";
        const [date = "", time = ""] = String(value).split(" ");
        return `${date} ${time.slice(0, 5)}`.trim();
    }

    function formatTime(value) {
        if (!value) return "-";
        const parts = String(value).split(" ");
        return (parts[1] || parts[0] || "-").slice(0, 5);
    }

    function eligibility(item) {
        const label = String(item.decision || "ELIGIBLE").toUpperCase();
        const reason = String(item.decision_reason || "Pass meets its satellite planning policy.");
        const rawClass = String(item.decision_class || "eligible").toLowerCase();
        const cls = ["target", "active", "eligible", "conflict", "blocked", "skipped"].includes(rawClass)
            ? rawClass
            : "eligible";
        return {label, reason, cls};
    }

    function satelliteClass(item) {
        const name = String(item.name || "").toUpperCase();
        if (name.includes("ISS")) return "iss";
        if (name.includes("M2 3") || name.includes("M2-3")) return "meteor-3";
        if (name.includes("M2 4") || name.includes("M2-4")) return "meteor-4";
        return "other";
    }

    function qualityDisplay(item) {
        const raw = String(item.quality?.label || "-").trim();
        const normalized = raw.toUpperCase();
        const labels = {
            "MATIG": ["FAIR", "fair"],
            "FAIR": ["FAIR", "fair"],
            "GOED": ["GOOD", "good"],
            "GOOD": ["GOOD", "good"],
            "ZEER GOED": ["VERY GOOD", "very-good"],
            "VERY GOOD": ["VERY GOOD", "very-good"],
            "UITSTEKEND": ["EXCELLENT", "excellent"],
            "EXCELLENT": ["EXCELLENT", "excellent"],
        };
        const [label, cls] = labels[normalized] || [raw || "-", "unknown"];
        return {label, cls};
    }

    function updateSummaryCard(id, value, alertWhenPositive = false) {
        const node = byId(id);
        if (!node) return;
        node.textContent = String(value);
        const card = node.closest("article");
        if (!card || !alertWhenPositive) return;
        const hasAlert = Number(value) > 0;
        card.classList.toggle("has-alert", hasAlert);
        card.classList.toggle("is-clear", !hasAlert);
    }

    function renderTleStatus(tle) {
        const node = byId("mission-planner-tle-status");
        if (!node) return;
        const stateName = String(tle?.state || "INVALID").toUpperCase();
        const ages = [tle?.weather?.age_hours, tle?.iss_voice?.age_hours]
            .map(Number)
            .filter(Number.isFinite);
        const age = ages.length ? Math.max(...ages) : null;
        node.textContent = stateName === "CURRENT"
            ? `TLE CURRENT · ${age?.toFixed(1) ?? "-"} h`
            : stateName === "STALE"
                ? `TLE STALE · ${age?.toFixed(1) ?? "-"} h`
                : "TLE INVALID";
        node.className = `mission-planner-tle-status is-${stateName.toLowerCase()}`;
        node.title = `${tle?.source || "CelesTrak"}; ISS 25544, METEOR 57166 and 59051`;
    }

    function renderSettings(profiles) {
        const form = byId("mission-planner-settings-form");
        if (!form || state.formDirty || form.contains(document.activeElement)) return;
        form.querySelectorAll("[data-planning-profile]").forEach(group => {
            const profile = profiles?.[group.dataset.planningProfile];
            if (!profile) return;
            group.querySelectorAll("[data-planning-field]").forEach(input => {
                const value = Number(profile[input.dataset.planningField]);
                if (Number.isFinite(value)) input.value = String(value);
            });
            const choice = group.querySelector("[data-frequency-choice]");
            const custom = group.querySelector("[data-frequency-custom]");
            if (choice && custom) {
                const frequency = Number(profile.frequency_mhz);
                choice.value = ["primary", "secondary", "custom"].includes(profile.frequency_choice)
                    ? profile.frequency_choice
                    : (frequency === 137.9 ? "primary" : frequency === 137.1 ? "secondary" : "custom");
                if (Number.isFinite(frequency)) custom.value = frequency.toFixed(4);
                updateFrequencyControl(group);
            }
        });
    }

    function updateFrequencyControl(group) {
        const choice = group.querySelector("[data-frequency-choice]");
        const custom = group.querySelector("[data-frequency-custom]");
        const customLabel = group.querySelector(".mission-planner-custom-frequency");
        if (!choice || !custom || !customLabel) return;
        const isCustom = choice.value === "custom";
        customLabel.hidden = !isCustom;
        custom.required = isCustom;
        if (!isCustom) {
            custom.value = choice.value === "secondary" ? "137.1000" : "137.9000";
        }
    }

    function utcToLocalInput(value) {
        const date = new Date(value);
        if (!Number.isFinite(date.getTime())) return "";
        return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    }

    function localInputToUtc(value, label) {
        const date = new Date(value);
        if (!value || !Number.isFinite(date.getTime())) throw new Error(`${label} is invalid.`);
        return date.toISOString();
    }

    function renderSstvEvent(payload) {
        renderIssEvent(payload);
        const form = byId("iss-sstv-event-form");
        if (!form || state.sstvEventDirty || form.contains(document.activeElement)) return;
        const settings = payload?.settings || {};
        byId("iss-sstv-enabled").checked = Boolean(settings.enabled);
        byId("iss-sstv-name").value = settings.name || "";
        byId("iss-sstv-start").value = utcToLocalInput(settings.start_utc);
        byId("iss-sstv-end").value = utcToLocalInput(settings.end_utc);
        byId("iss-sstv-frequency").value = (Number(settings.frequency_hz || 0) / 1000000).toFixed(6);
        byId("iss-sstv-mode").value = settings.mode || "robot36";
        const decoder = payload?.decoder || {};
        const decoderNode = byId("iss-sstv-decoder-status");
        if (decoderNode) {
            decoderNode.textContent = decoder.available
                ? `SSTV decoder ready · ${decoder.version}`
                : `SSTV decoder unavailable · ${decoder.error || "complete audio setup with the Update button"}`;
            decoderNode.classList.toggle("error-text", !decoder.available);
        }
        const startLabel = new Date(settings.start_utc).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
        const endLabel = new Date(settings.end_utc).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
        const status = String(payload?.event_status || "unknown").toUpperCase();
        const statusNode = byId("iss-sstv-event-status");
        if (statusNode) statusNode.textContent = status;
        const eventMessage = byId("iss-sstv-event-message");
        if (eventMessage) {
            eventMessage.textContent = `${settings.name || "ISS SSTV event"} · ${status} · ${startLabel}–${endLabel} · ${ (Number(settings.frequency_hz || 0) / 1000000).toFixed(3) } MHz, ${String(settings.mode || "robot36").toUpperCase()}.`;
        }
    }

    async function loadSstvAnnouncements() {
        const node = byId("iss-sstv-announcement-status");
        try {
            const response = await fetch("/api/iss-sstv/announcements", {cache: "no-store"});
            const data = await response.json();
            if (!response.ok || !data.ok) throw new Error("unavailable");
            const ended = data.end_utc && Date.parse(data.end_utc) < Date.now();
            if (node) node.textContent = ended
                ? "Latest announced event has ended. Waiting for the next ARISS announcement."
                : "Latest ARISS notice · " + data.published + " · review dates before scheduling.";
            const text = byId("iss-sstv-announcement-text");
            if (text) text.textContent = data.excerpt || "";
        } catch (_) {
            if (node) node.textContent = "Announcements unavailable. Open ARISS for the latest information.";
        }
    }

    async function loadSstvEvent() {
        const requestId = ++state.eventRequest;
        try {
            const response = await fetch("/api/iss-sstv/settings", {cache: "no-store"});
            const payload = await response.json();
            if (!response.ok || payload.ok === false) throw new Error(payload.error || "ISS SSTV event settings are unavailable.");
            if (requestId === state.eventRequest) renderSstvEvent(payload);
        } catch (error) {
            if (requestId !== state.eventRequest) return;
            renderIssEvent(null);
            const message = byId("iss-sstv-event-message");
            if (message && !state.sstvEventDirty) message.textContent = `ISS SSTV settings unavailable: ${error.message}`;
        }
    }

    async function saveSstvEvent(event) {
        event.preventDefault();
        if (state.busy) return;
        const form = event.currentTarget;
        const button = form.querySelector('button[type="submit"]');
        state.busy = true;
        if (button) button.disabled = true;
        const message = byId("iss-sstv-event-message");
        if (message) message.textContent = "Saving ISS SSTV event…";
        try {
            const settings = {
                enabled: Boolean(byId("iss-sstv-enabled").checked),
                name: String(byId("iss-sstv-name").value || "").trim(),
                start_utc: localInputToUtc(byId("iss-sstv-start").value, "Start time"),
                end_utc: localInputToUtc(byId("iss-sstv-end").value, "End time"),
                frequency_hz: Math.round(Number(byId("iss-sstv-frequency").value) * 1000000),
                mode: byId("iss-sstv-mode").value
            };
            const response = await fetch("/api/iss-sstv/settings", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify(settings)
            });
            const payload = await response.json();
            if (!response.ok || payload.ok === false) throw new Error(payload.error || "Could not save the ISS SSTV event.");
            state.sstvEventDirty = false;
            ++state.eventRequest;
            renderSstvEvent(payload);
            if (message) message.textContent = payload.message || "ISS SSTV event saved. Matching Mission Queue passes update immediately.";
            await loadPlanner({quiet: true});
        } catch (error) {
            if (message) message.textContent = `ISS SSTV event not saved: ${error.message}`;
        } finally {
            state.busy = false;
            if (button) button.disabled = false;
        }
    }

    function render(payload) {
        const queue = Array.isArray(payload.queue) ? payload.queue : [];
        renderIssNext(queue);
        renderSettings(payload.planning_profiles || payload.planning_policy?.profiles || {});
        renderTleStatus(payload.tle_status || {});
        updateSummaryCard("mission-planner-pass-count", queue.length);
        updateSummaryCard("mission-planner-conflict-count", payload.conflicts || 0, true);
        updateSummaryCard("mission-planner-skipped-count", payload.skipped || 0, true);
        setText("mission-planner-window", `${payload.hours_ahead || 48} hours`);

        const body = byId("mission-planner-table-body");
        if (!body) return;
        if (!queue.length) {
            body.innerHTML = '<tr><td colspan="8" class="mission-planner-empty">No eligible missions found in the planning window.</td></tr>';
            return;
        }

        body.innerHTML = queue.map((item) => {
            const result = eligibility(item);
            const receiver = item.active_receiver || item.reserved_receiver || item.configured_receiver || item.receiver || "-";
            const elevation = Number(item.max_elevation);
            const frequency = Number(item.frequency_mhz);
            const begin = Number(item.begin_elevation);
            const close = Number(item.close_elevation);
            const quality = qualityDisplay(item);
            const satellite = satelliteClass(item);
            const windowAngles = Number.isFinite(begin) && Number.isFinite(close)
                ? `${begin.toFixed(1)}° rising · ${close.toFixed(1)}° falling`
                : "-";
            return `<tr class="mission-planner-row is-${escapeHtml(result.cls)} is-${escapeHtml(satellite)}">
                <td class="mission-planner-satellite-cell"><span class="mission-planner-satellite-marker" aria-hidden="true"></span><span class="mission-planner-satellite-copy"><strong>${escapeHtml(item.name || "Unknown satellite")}</strong><span>${escapeHtml(issMissionLabel(item) || item.mode || item.pipeline || "-")}</span></span></td>
                <td class="mission-planner-window-cell"><strong>${escapeHtml(formatDateTime(item.start))} → ${escapeHtml(formatTime(item.end))}</strong><small>${escapeHtml(windowAngles)}</small></td>
                <td>${Number.isFinite(elevation) ? `${elevation.toFixed(1)}°` : "-"}</td>
                <td class="mission-planner-frequency">${issMissionLabel(item) ? frequencyLabel(item.frequency) : (Number.isFinite(frequency) ? `${frequency.toFixed(3)} MHz` : "-")}</td>
                <td class="mission-planner-receiver">${escapeHtml(receiver)}</td>
                <td><span class="mission-planner-quality is-${escapeHtml(quality.cls)}">${escapeHtml(quality.label)}</span></td>
                <td><span class="mission-planner-state is-${escapeHtml(result.cls)}">${escapeHtml(result.label)}</span></td>
                <td class="mission-planner-reason">${escapeHtml(result.reason)}</td>
            </tr>`;
        }).join("");
    }

    async function loadPlanner({quiet = false} = {}) {
        const requestId = ++state.queueRequest;
        try {
            const response = await fetch("/api/mission-queue?limit=50&hours=48", {cache: "no-store"});
            const payload = await response.json();
            if (!response.ok || payload.ok === false) throw new Error(payload.error || "Mission Planner is unavailable.");
            if (requestId !== state.queueRequest) return;
            render(payload);
            if (!quiet) {
                setMessage(`Updated ${new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"})}.`);
            }
        } catch (error) {
            if (requestId !== state.queueRequest) return;
            renderIssNext([], false);
            setMessage(`Refresh failed: ${error.message}`, true);
        }
    }

    function collectProfiles(form) {
        const profiles = {};
        form.querySelectorAll("[data-planning-profile]").forEach(group => {
            const values = {};
            group.querySelectorAll("[data-planning-field]").forEach(input => {
                values[input.dataset.planningField] = Number(input.value);
            });
            if (values.begin_elevation > values.minimum_peak_elevation) {
                throw new Error(`${group.querySelector("legend")?.textContent || "Profile"}: begin angle exceeds minimum peak.`);
            }
            if (values.close_elevation > values.minimum_peak_elevation) {
                throw new Error(`${group.querySelector("legend")?.textContent || "Profile"}: close angle exceeds minimum peak.`);
            }
            const frequencyChoice = group.querySelector("[data-frequency-choice]");
            const customFrequency = group.querySelector("[data-frequency-custom]");
            if (frequencyChoice && customFrequency) {
                const choice = frequencyChoice.value;
                const frequencyMhz = choice === "primary"
                    ? 137.9
                    : choice === "secondary"
                        ? 137.1
                        : Number(customFrequency.value);
                if (!Number.isFinite(frequencyMhz) || frequencyMhz < 136 || frequencyMhz > 138) {
                    throw new Error(`${group.querySelector("legend")?.textContent || "Profile"}: custom frequency must be between 136 and 138 MHz.`);
                }
                values.frequency_choice = choice;
                values.frequency_hz = Math.round(frequencyMhz * 1000000);
            }
            profiles[group.dataset.planningProfile] = values;
        });
        return profiles;
    }

    async function savePassWindows(event) {
        event.preventDefault();
        if (state.busy) return;
        const form = event.currentTarget;
        const button = form.querySelector('button[type="submit"]');
        state.busy = true;
        if (button) button.disabled = true;
        setMessage("Saving satellite plans...");
        try {
            const profiles = collectProfiles(form);
            const response = await fetch("/api/weather-planning", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({profiles}),
            });
            const payload = await response.json();
            if (!response.ok || payload.ok === false) throw new Error(payload.message || "Save failed.");
            state.formDirty = false;
            renderSettings(payload.settings?.profiles || {});
            renderTleStatus(payload.tle || {});
            setMessage(payload.message || "Satellite plans saved.");
            window.dispatchEvent(new CustomEvent("sdrcc:weather-planning-changed", {detail: payload.settings}));
            await loadPlanner({quiet: true});
        } catch (error) {
            setMessage(`Save failed: ${error.message}`, true);
        } finally {
            state.busy = false;
            if (button) button.disabled = false;
        }
    }

    async function refreshTleAndPlanning() {
        if (state.busy) return;
        const button = byId("mission-planner-refresh");
        state.busy = true;
        if (button) button.disabled = true;
        setMessage("Checking the validated CelesTrak TLE cache...");
        try {
            const response = await fetch("/api/weather-planning", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({action: "refresh"}),
            });
            const payload = await response.json();
            if (!response.ok || payload.ok === false) throw new Error(payload.error || payload.message || "TLE refresh failed.");
            renderTleStatus(payload.tle || {});
            setMessage(payload.warning && payload.error
                ? `${payload.message} ${payload.error}`
                : (payload.message || "TLE cache checked."), Boolean(payload.warning));
            await loadPlanner({quiet: true});
        } catch (error) {
            setMessage(`Refresh failed: ${error.message}`, true);
        } finally {
            state.busy = false;
            if (button) button.disabled = false;
        }
    }

    const form = byId("mission-planner-settings-form");
    form?.addEventListener("input", () => { state.formDirty = true; });
    form?.querySelectorAll("[data-frequency-choice]").forEach(control => {
        control.addEventListener("change", () => {
            updateFrequencyControl(control.closest("[data-planning-profile]"));
            state.formDirty = true;
        });
    });
    form?.addEventListener("submit", savePassWindows);
    const sstvForm = byId("iss-sstv-event-form");
    sstvForm?.addEventListener("input", () => { state.sstvEventDirty = true; });
    sstvForm?.addEventListener("submit", saveSstvEvent);
    byId("mission-planner-refresh")?.addEventListener("click", refreshTleAndPlanning);
    window.addEventListener("sdrcc:weather-planning-changed", () => loadPlanner({quiet: true}));
    loadPlanner();
    loadSstvEvent();
    loadSstvAnnouncements();
    window.setInterval(loadSstvAnnouncements, 3600000);
    state.timer = window.setInterval(() => {
        loadPlanner({quiet: true});
        loadSstvEvent();
    }, 15000);
})();
