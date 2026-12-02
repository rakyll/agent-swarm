// Sanity check for the simulator in swarms.html: node viz/check_sim.js
const fs = require("fs");
const html = fs.readFileSync(__dirname + "/swarms.html", "utf8");
const src = html.slice(html.indexOf("const RETRY"), html.indexOf("const stateAt"));
const { PATTERNS, simulate, synthetic, stepTimes } = new Function(src + "; return { PATTERNS, simulate, synthetic, stepTimes };")();
const assert = (c, m) => { if (!c) { console.error("FAIL:", m); process.exit(1); } };
const run = (key, cap, live) => { const p = PATTERNS.find(p => p.key === key); return simulate(p, cap ?? p.cap, live ?? p.live); };
const PENDING_ = ["waiting", "queued", "starting", "running"];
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

// Synthetic swarms: deterministic per seed, always run to the end, and obey the cluster's room.
const sig = p => JSON.stringify(p.tasks) + p.cap;
assert(sig(synthetic(42)) === sig(synthetic(42)) && sig(synthetic(42)) !== sig(synthetic(43)), "a seed always gives the same swarm");
let shapes = { tasks: 0, ws: 0, fail: 0, followUp: 0, retries: 0 };
for (let seed = 1; seed <= 300; seed++) {
  const p = synthetic(seed), r = simulate(p, p.cap, p.live), ids = new Set(p.tasks.map(x => x.id));
  assert(ids.size === p.tasks.length, `seed ${seed}: task names are unique`);
  assert(p.tasks.every(x => (x.after || []).every(a => ids.has(a))), `seed ${seed}: dependencies exist`);
  assert(!p.tasks.some(x => x.ws) || p.workspace, `seed ${seed}: bound tasks have a workspace`);
  assert(!r.tasks.some(x => PENDING_.includes(x.status)), `seed ${seed}: something still pending`);
  for (let t = 0; t < r.end; t++) {
    const busy = r.tasks.filter(x => ["running", "starting"].includes(at(x, t))).length;
    assert(busy <= p.cap, `seed ${seed}: never more than ${p.cap} on the cluster (t=${t})`);
  }
  // Playback steps: strictly increasing, starting at 0, covering every state change.
  const st = stepTimes(r), all = r.tasks.flatMap(x => x.hist.map(h => h.t));
  assert(st[0] === 0 && st.every((v, i) => i === 0 || v > st[i - 1]), `seed ${seed}: steps increase`);
  assert(all.every(v => st.includes(v)) && st.every(v => v === 0 || all.includes(v)), `seed ${seed}: one step per change`);
  shapes.tasks += p.tasks.length; shapes.ws += !!p.workspace; shapes.fail += p.tasks.some(x => x.fail);
  shapes.followUp += p.tasks.some(x => x.followUp); shapes.retries += r.tasks.some(x => x.hist.some(h => h.retry));
}
console.log(`synthetic: 300 swarms, ${(shapes.tasks / 300).toFixed(1)} tasks on average; with a workspace ${shapes.ws}, ` +
  `a failure ${shapes.fail}, a follow-up ${shapes.followUp}, cluster-full retries ${shapes.retries}`);
const fan = run("fanout");
console.log(`fanout: ${fan.end}s of simulated time in ${stepTimes(fan).length} steps`);
console.log("ok");
