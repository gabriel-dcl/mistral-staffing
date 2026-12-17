import assert from "node:assert/strict";
import test from "node:test";
import { buildStaffingPatch, staffingDraft } from "../.test-build/state/requestEditor.js";
import { cutoverOutcome } from "../.test-build/state/cutoverOutcome.js";

const request = {
  kind: "delivery",
  search_expansion: {
    job_slug: "applied-ai-engineer",
    explicit_primary_skills: ["rag"],
    emerging_skills: ["custom-llm", "rag"],
  },
  skills_summary: "python, llm, rag, custom-llm",
  headcount_needed: 1,
  fte_per_slot: 0.5,
  start_date: "2026-03-02",
  end_date: "2026-03-31",
  region: "EMEA",
  work_mode: "remote_ok",
};

test("a customer rename does not resubmit implicit job skills", () => {
  const base = staffingDraft("Acme", request);
  assert.deepEqual(base.skills, ["rag", "custom-llm"]);
  assert.deepEqual(buildStaffingPatch(base, { ...base, customer: " New name " }), { customer_name: "New name" });
});

test("reordering or reverting chips does not alter skill weights, an intentional edit does", () => {
  const base = staffingDraft("Acme", request);
  assert.deepEqual(buildStaffingPatch(base, { ...base, skills: [...base.skills].reverse() }), {});
  assert.deepEqual(buildStaffingPatch(base, { ...base, skills: ["python"] }), { primary_skill_slugs: ["python"] });
  assert.deepEqual(buildStaffingPatch(base, { ...base, skills: [] }), { primary_skill_slugs: [] });
});

test("legacy workshop fields do not produce unrelated changes on a rename", () => {
  const base = staffingDraft("Acme", { ...request, kind: "workshop", adhoc_hours: 0, search_expansion: {} });
  assert.deepEqual(base.skills, ["python", "llm", "rag", "custom-llm"]);
  assert.deepEqual(buildStaffingPatch(base, { ...base, customer: "Beta" }), { customer_name: "Beta" });
});

test("a blocked FTE increase is never displayed as a successful change", () => {
  const result = cutoverOutcome({ evaluated: { overall_status: "ready_for_replan" }, applied: { applied: false, status: "blocked" } });
  assert.equal(result.kind, "error");
  assert.match(result.label, /bloqué/);
  assert.match(result.message, /Aucune modification/);
});

test("a mixed outcome takes precedence over the generic applied flag", () => {
  const result = cutoverOutcome({ evaluated: {}, applied: { applied: true, status: "partial" } });
  assert.equal(result.success, false);
  assert.match(result.label, /partiellement/);
  assert.equal(cutoverOutcome({ evaluated: {}, applied: { applied: true, status: "applied" } }).success, true);
});
