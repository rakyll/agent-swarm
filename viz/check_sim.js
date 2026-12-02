// Sanity check for the simulator in swarms.html: node viz/check_sim.js
const fs = require("fs");
const html = fs.readFileSync(__dirname + "/swarms.html", "utf8");
const src = html.slice(html.indexOf("const RETRY"), html.indexOf("const stateAt"));
const { PATTERNS, simulate } = new Function(src + "; return { PATTERNS, simulate };")();
const assert = (c, m) => { if (!c) { console.error("FAIL:", m); process.exit(1); } };
const run = (key, cap, live) => { const p = PATTERNS.find(p => p.key === key); return simulate(p, cap ?? p.cap, live ?? p.live); };
const st = (r, id) => r.tasks.find(x => x.id === id).status;

for (const p of PATTERNS) {
  const r = simulate(p, p.cap, p.live);
  console.log(`${p.key.padEnd(10)} end=${String(r.end).padStart(4)}s  ${r.tasks.map(x => `${x.id}=${x.status}`).join(" ")}`);
  assert(!r.tasks.some(x => ["waiting", "queued", "starting", "running"].includes(x.status)), `${p.key}: something still pending`);
}
let r = run("pipeline");
const s = id => r.tasks.find(x => x.id === id).hist.find(h => h.s === "starting").t;
assert(s("clean") > s("fetch") && s("report") > s("analyze"), "pipeline stages run in order");
r = run("mapreduce");
assert(s("merge") >= Math.max(...[1, 2, 3, 4, 5, 6].map(i => r.tasks.find(x => x.id === `shard-${i}`).endT)), "merge waits for every shard");
r = run("cascade");
assert(st(r, "parse") === "skipped" && st(r, "chart") === "skipped" && st(r, "summarize") === "done:0", "cascade skips downstream only");
r = run("followup");
assert(st(r, "build") === "done:1" && st(r, "build-2gi") === "done:0" && st(r, "test") === "done:0", "follow-up recovers");
r = run("capacity", 3);
const retries = r.tasks.reduce((n, x) => n + x.hist.filter(h => h.retry).length, 0);
assert(retries > 0, "a full cluster causes retries");
const at = (x, t) => { let c = null; for (const h of x.hist) if (h.t <= t) c = h.s; return c; };
for (let t = 0; t < r.end; t++) {
  const busy = r.tasks.filter(x => ["running", "starting"].includes(at(x, t))).length;
  assert(busy <= 3, `never more than 3 on the cluster (t=${t})`);
  assert(busy === 3 || !r.tasks.some(x => at(x, t) === "queued"), `no idle worker while a task is queued (t=${t})`);
}
r = run("capacity", 12, 4);
assert(r.tasks.every(x => !x.hist.some(h => h.retry)), "under the live-task limit, nothing hits the cluster");
console.log(`capacity: ${retries} start retries with room for 3; job-10: ` +
  run("capacity", 3).tasks[9].hist.map(h => `${h.t}s ${h.s}`).join(", "));
console.log("ok");
