// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The storage admin decides a row's buttons from the row alone and leaves the
// rest to the API, whose refusals say why. Run by `make ci-test-webapp-js`, or
// `bun <this file>`.

const fs = require("fs");
const assert = require("assert");
const path = require("path");

const src = fs.readFileSync(path.join(__dirname, "..", "storage.js"), "utf8");

function extract (name) {
  const start = src.indexOf("function " + name + " ");
  assert.ok(start !== -1, "could not find function " + name);
  const end = src.indexOf("\n}", start);
  return src.slice(start, end + 2);
}

const names = [
  "storageRegistryAction",
  "storageActionAllowed",
  "storageModalButtonAllowed",
  "storageBatchReport",
  "storageNoticeHtml",
  "storageRowActions",
  "formatEta",
  "renderQueueEstimate",
  "baseChangeApplyNotice",
];
const ctx = {};
new Function(
  "ctx",
  names.map(extract).join("\n") + "\n" + names.map(n => `ctx.${n} = ${n};`).join("\n")
)(ctx);

function classes (row) {
  return ctx.storageRowActions(row).join(" ");
}

// --- a row offers what its own status and perms allow ----------------------
const desktop = { id: "leaf", status: "ready", perms: ["r", "w"] };
assert.ok(classes(desktop).includes("btn-sparsify-now"));
assert.ok(classes(desktop).includes("btn-dig-holes-now"));
assert.ok(classes(desktop).includes("btn-check-integrity"));
assert.ok(!classes(desktop).includes("data-maybe-base"));
assert.ok(!classes(desktop).includes("btn-base-change-apply"));
console.log("a ready writable disk offers its writers, none of a base: PASS");

// A read-only disk may be a base its descendants read; offer the dig (the API
// prepares a copy of a base and refuses anything else).
const readOnly = { id: "tpl", status: "ready", perms: ["r"] };
assert.ok(classes(readOnly).includes("btn-dig-holes-now"));
assert.ok(classes(readOnly).includes("data-maybe-base"));
assert.ok(classes(readOnly).includes("btn-sparsify-now"));
console.log("a read-only base disk is offered a dig that may prepare a copy: PASS");

// A base with a prepared copy offers its swap and its discard, damaged too.
for (const status of ["ready", "damaged"]) {
  const prepared = { id: "b", status, perms: ["r"], pending_actions: { swap_base: { since: 1 } } };
  assert.ok(classes(prepared).includes("btn-base-change-apply"), status);
  assert.ok(classes(prepared).includes("btn-base-change-discard"), status);
}
const swapping = { id: "b", status: "maintenance", perms: ["r"], pending_actions: { swap_base: { since: 1 } } };
assert.ok(!classes(swapping).includes("btn-base-change-apply"));
console.log("a prepared copy is offered to swap in or discard, not while swapping: PASS");

assert.ok(ctx.baseChangeApplyNotice("b", { task_id: "t" }).startsWith("Swapping"));
assert.ok(ctx.baseChangeApplyNotice("b", { stopping: ["d1", "d2"] }).includes("Stopping 2"));
console.log("the swap says whether it stopped desktops first: PASS");

const busy = { id: "busy", status: "maintenance", perms: ["r", "w"] };
assert.ok(!classes(busy).includes("btn-dig-holes-now"));
assert.ok(!classes(busy).includes("btn-sparsify-now"));
assert.ok(classes(busy).includes("btn-find"));
console.log("a disk not ready offers no writer: PASS");

// --- the listing is not asked for per-row actions --------------------------
assert.ok(classes({ ...desktop, allowed_actions: [] }).includes("btn-dig-holes-now"));
assert.ok(!src.includes("write_lock"));
console.log("rows ignore allowed_actions and no lock is shown: PASS");

// --- the search modal follows what search-info admits ----------------------
const info = { status: "ready", allowed_actions: ["check_integrity", "derive", "find", "sparsify"] };
assert.strictEqual(ctx.storageModalButtonAllowed(info, "btn btn-info btn-xs btn-modal-dig-holes"), false);
assert.strictEqual(ctx.storageModalButtonAllowed(info, "btn btn-info btn-xs btn-modal-sparsify"), true);
assert.strictEqual(ctx.storageModalButtonAllowed(info, "btn btn-info btn-xs btn-modal-create"), true);
assert.strictEqual(ctx.storageModalButtonAllowed({ status: "maintenance" }, "btn-modal-sparsify"), false);
assert.strictEqual(ctx.storageModalButtonAllowed({ status: "maintenance" }, "btn-modal-find"), true);
console.log("the modal follows search-info: PASS");

// --- the search modal offers a read-only base its dig, API decides ----------
// a read-only disk is offered the dig; the API refuses a non-base.
const roBase = { status: "ready", perms: ["r"], allowed_actions: ["check_integrity", "find"] };
assert.strictEqual(ctx.storageModalButtonAllowed(roBase, "btn btn-modal-dig-holes"), true);
// a writable disk still follows allowed_actions (a writable leaf with children is refused)
const rwLeaf = { status: "ready", perms: ["r", "w"], allowed_actions: ["check_integrity", "find"] };
assert.strictEqual(ctx.storageModalButtonAllowed(rwLeaf, "btn-modal-dig-holes"), false);
console.log("the modal offers a read-only base its dig and the API decides: PASS");

// --- a bulk dig says why disks were left out, one line per reason -----------
const report = ctx.storageBatchReport({
  queued: 1,
  results: [
    { storage_id: "a", task_id: "t-a" },
    { storage_id: "b", description_code: "storage_has_children", message: "Storage b has children storages that depend on it as backing file" },
    { storage_id: "c", description_code: "storage_has_children" },
  ],
});
assert.strictEqual(report.refused, 2);
assert.ok(report.text.startsWith("Queued on 1 of 3 disk(s)."));
assert.ok(report.text.includes("<br>2 refused: storage_has_children (b, c)"));
console.log("the bulk report gives each reason with the disks it refused: PASS");

// --- the bulk dig has no per-status path ------------------------------------
assert.ok(!src.includes("dig-holes/${status}"));
assert.ok(!/if \(status = "/.test(src));
console.log("no per-status dig and no status assignment in a test: PASS");

// --- the row dig verifies when asked; a base is the API's to change on a copy --
assert.ok(src.includes("dig-holes/priority/low?verify=${verify}"));
assert.ok(src.includes('class="dig-holes-verify"'));
assert.ok(!src.includes("force-verify"));
assert.ok(src.includes("base-change/apply?force=${force}"));
console.log("the row dig sends verify from its checkbox; the swap sends force: PASS");

// --- a queued task shows its position and ETA -------------------------------
assert.ok(src.includes("rowData.queue_position = data.effective_position"));
assert.strictEqual(ctx.renderQueueEstimate({ queue_position: 4, eta_seconds: 150 }), "<small>queued #4, ETA ~3 min</small>");
assert.strictEqual(ctx.renderQueueEstimate({ queue_position: null }), "");
assert.strictEqual(ctx.formatEta(null), "unknown");
assert.strictEqual(ctx.formatEta(7200), "~2.0 h");
console.log("a queued task shows its position and ETA: PASS");
