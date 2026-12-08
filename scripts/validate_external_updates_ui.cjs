const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "..");
const read = p => fs.readFileSync(path.join(root, p), "utf8");
const html = read("dashboard/templates/index.html");
const app = read("dashboard/app.py");
const css = read("dashboard/static/css/system.css");
const installer = read("install.sh");
const updater = read("scripts/sdrcc_update.py");
const manifest = JSON.parse(read("scripts/install/update_manifest.json"));
assert(!html.includes("External Software · Versions"));
assert(!html.includes("External Software Updates"));
assert(!html.includes("external-update"));
assert(!html.includes("external_updates.js"));
assert(!app.includes("from core import external_updates"));
assert(!app.includes('"/api/external-updates'));
assert(!css.includes("#external-updates"));
for (const retired of ["core/external_updates.py", "dashboard/static/js/external_updates.js", "scripts/validate_external_updates.py"]) {
    assert(!Object.hasOwn(manifest, retired), "Retired path in update manifest: " + retired);
}
for (const asset of ["radio.js", "radio_view.js", "system.css"]) {
    assert(html.includes(asset + "?v={{ asset_version }}"), "Stale cache key: " + asset);
}
assert(!app.includes("EXTERNAL_UPDATE_HELPER"));
assert(!installer.includes("scripts/sdrcc_external_update.py"));
assert(!installer.includes('cat >"$tmp/sdrcc-external-update"'));
assert(!updater.includes('"scripts/sdrcc_external_update.py"'));
assert(app.includes('"/api/update/install"'));
console.log("PASS: external versions panel retired, managed update retained, current cache keys.");
