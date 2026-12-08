/* Bridge Display maintenance; no receiver or mission actions. */
(() => {
    "use strict";
    const el = id => document.getElementById(id);
    const panel = el("bridge-display");
    if (!panel) return;
    let state = null, busy = false, refreshing = false, revision = 0;
    const endpoint = "/api/bridge/settings";
    const result = el("bridge-display-result");
    const status = (message) => {result.textContent = message;};
    const setHidden = (id, value) => {el(id).hidden = value;};
    const localHost = ["localhost","127.0.0.1","[::1]","::1"].includes(window.location.hostname);
    function render(data) {
        state = data;
        const enabled = data.enabled === true, editable = data.editable === true;
        const badge = el("bridge-display-badge");
        badge.textContent = enabled ? "ENABLED" : "DISABLED";
        badge.dataset.state = enabled ? "enabled" : "disabled";
        el("bridge-display-auth").textContent = enabled ? "Operator login required" : "Unrestricted (legacy mode)";
        el("bridge-display-sync").textContent = !enabled ? "Disabled"
            : data.following ? "Following operator" : "Waiting for shared map";
        setHidden("bridge-display-viewer", !enabled);
        setHidden("bridge-display-form", !editable);
        setHidden("bridge-display-setup-note", editable || enabled);
        setHidden("bridge-display-current-row", !enabled);
        setHidden("bridge-display-disable", !enabled);
        setHidden("bridge-display-logout", !enabled);
        el("bridge-display-current").required = enabled;
        el("bridge-display-save").textContent = enabled ? "Change operator password" : "Enable Bridge Display";
        el("bridge-display-url").value = window.location.origin + "/bridge";
        if (localHost) el("bridge-display-url-note").textContent =
            "This is the local preview URL. On a separate screen, replace the local address with the SDRCC host's LAN IP. Never sign in on the viewer.";
    }
    function controls(disabled) {
        for (const id of ["bridge-display-save","bridge-display-disable","bridge-display-logout",
            "bridge-display-current","bridge-display-password","bridge-display-confirm"]) el(id).disabled = disabled;
    }
    async function refresh() {
        if (busy || refreshing) return;
        refreshing = true;
        const requestRevision = revision;
        try {
            const response = await fetch(endpoint,{cache:"no-store"});
            if (requestRevision !== revision || busy) return;
            if (response.status === 401) {
                status("Operator login required. Reload the dashboard to sign in.");
                setHidden("bridge-display-form",true);
                state = null;
                return;
            }
            if (!response.ok) throw new Error("HTTP " + response.status);
            const data = await response.json();
            if (requestRevision !== revision || busy) return;
            render(data);
            if (result.textContent.startsWith("Reading")) status(data.enabled
                ? "Bridge Display is active. Share a map from the operator screen."
                : "Bridge Display is optional and disabled by default.");
        } catch (_) {
            if (requestRevision === revision && !busy) {
                el("bridge-display-badge").dataset.state = "error";
                el("bridge-display-badge").textContent = "OFFLINE";
                status("Bridge status unavailable. Refresh to retry.");
            }
        } finally {refreshing = false;}
    }
    async function save(action) {
        if (busy || !state?.editable || !state.csrf) return;
        const password = el("bridge-display-password").value;
        const confirmation = el("bridge-display-confirm").value;
        const current = el("bridge-display-current").value;
        if (action !== "disable" && (password.length < 14 || password !== confirmation)) {
            status("New passwords must match and contain at least 14 characters.");return;
        }
        if (state.enabled && !current) {
            status("Enter the current operator password first.");return;
        }
        if (action === "disable" && !window.confirm("Disable Bridge Display and remove operator authentication? Anyone with network access to SDRCC will be able to operate it.")) return;
        if (action === "enable" && !window.confirm("Enable operator login? Existing Android/PWA and API clients without login support will stop working until Bridge Display is disabled.")) return;
        busy = true; revision++; controls(true);
        status("Saving Bridge Display configuration…");
        try {
            const payload = {action,csrf:state.csrf,current_password:current};
            if (action === "disable") payload.confirm_disable = true;
            else Object.assign(payload,{password,confirm_password:confirmation});
            const response = await fetch(endpoint,{method:"POST",
                headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
            if (response.status === 401 || response.status === 403) throw new Error("Access denied. Reload the dashboard and sign in or use the local browser.");
            const data = await response.json();
            if (!response.ok || !data.ok) throw new Error(data.error || "Save failed");
            if (data.login_required) {
                status("Saved. Sign in with the new operator password.");
                window.location.assign("/bridge/login");
                return;
            }
            if (data.reload) {
                status("Bridge Display disabled.");
                window.location.hash = "bridge-display";
                window.location.reload();
                return;
            }
            render(data);status("Saved.");
        } catch (error) {status(error.message || "Save failed");}
        finally {
            el("bridge-display-current").value = "";
            el("bridge-display-password").value = "";
            el("bridge-display-confirm").value = "";
            busy = false;controls(false);
        }
    }
    el("bridge-display-form").addEventListener("submit", event => {
        event.preventDefault();
        void save(state?.enabled ? "password" : "enable");
    });
    el("bridge-display-disable").addEventListener("click", () => void save("disable"));
    el("bridge-display-copy").addEventListener("click", async () => {
        const input = el("bridge-display-url");
        try {
            if (!navigator.clipboard?.writeText) throw new Error("Clipboard API unavailable");
            await navigator.clipboard.writeText(input.value);status("Bridge URL copied.");
        } catch (_) {
            input.focus();input.select();
            try {if (document.execCommand("copy")) {status("Bridge URL copied.");return;}} catch (_) {}
            status("URL selected. Press Ctrl+C to copy.");
        }
    });
    el("bridge-display-open").addEventListener("click", () => window.open("/bridge","_blank","noopener"));
    el("bridge-display-logout").addEventListener("click", () => {
        if (!state?.logout_csrf || busy) return;
        const form = document.createElement("form");
        form.method = "POST"; form.action = "/bridge/logout";
        const input = document.createElement("input");
        input.type = "hidden"; input.name = "csrf"; input.value = state.logout_csrf;
        form.appendChild(input);document.body.appendChild(form);form.submit();
    });
    panel.addEventListener("toggle", () => {if (panel.open) void refresh();});
    if (window.location.hash === "#bridge-display") {
        const parent = panel.closest(".system-maintenance-card-v0540f");
        if (parent) parent.open = true;
        panel.open = true;
    }
    void refresh();
    window.setInterval(() => {if (panel.open && !document.hidden) void refresh();},5000);
})();
