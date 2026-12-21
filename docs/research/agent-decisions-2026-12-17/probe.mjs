import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { join } from "node:path";
import { runInNewContext } from "node:vm";

const take = (file, first = 1, last = Infinity) =>
  readFileSync(join(process.argv[2], "oc", file), "utf8")
    .split(/\r?\n/).slice(first - 1, last).join("\n");
function load(blocks, names) {
  const src = blocks.join("\n").replace(/^export /gm, "");
  return runInNewContext(stripTypeScriptTypes(src) + "\n({" + names.join(",") + "})", {}, {timeout: 3000});
}
const out = {};
const agent = "packages/agent-core/src/";
const norm = "packages/normalization-core/src/";
const web = "src/agents/tools/web-fetch";
const loop = load([
  take(norm + "stable-stringify.ts"), take(agent + "internal-hooks.ts", 13, 23),
  take(agent + "tool-repeat-guard.ts", 6, 100), take(agent + "tool-repeat-guard.ts", 117, 128)
], ["createToolRepeatState","observeToolRepeat","createToolRepeatStopResult"]);
function simulate(repeatable, changingArgument, changingOutput) {
  const state = loop.createToolRepeatState();
  const tool = { name: "read_next", repeatable };
  const events = [], values = [];
  for (let i = 1; i <= 20; i++) {
    const v = loop.observeToolRepeat(state, {
      name: tool.name, id: String(i), arguments: changingArgument ? {page: i} : {},
    }, tool);
    if (v) events.push(v.kind + "@" + v.count);
    if (v?.kind === "stop") {
      assert.equal(loop.createToolRepeatStopResult(v).terminate, true);
      break;
    }
    values.push(changingOutput ? "item-" + i : "item-1");
  }
  return {events, executed_in_fixture: values.length, unique_values: new Set(values).size};
}
out.O1 = {
  stream: simulate(undefined,false,true), stuck: simulate(undefined,false,false),
  repeatable: simulate(true,false,true), cursor: simulate(undefined,true,true)
};
assert.deepEqual(out.O1.stream.events, ["note@3","stop@20"]);
assert.deepEqual(out.O1.stuck.events, out.O1.stream.events);
assert.equal(out.O1.repeatable.executed_in_fixture, 20);
assert.equal(out.O1.cursor.executed_in_fixture, 20);

const classify = load([take(norm + "record-coerce.ts"), take(norm + "string-coerce.ts"),
  take("src/agents/tool-result-error.ts", 3)], ["resolveToolResultFailureKind"]);
out.O2 = [
  {status: "failed", job_id: 7}, {status: "failed", job_id: 7, ok: true},
  {exitCode: 1}, {exitCode: 1, status: "completed"}, {status: "completed", timedOut: true},
].map(details => [details, classify.resolveToolResultFailureKind({details}) ?? null]);
assert.deepEqual(out.O2.map(pair => pair[1]), ["failed",null,"failed",null,"timed_out"]);

// Execute the actual conditional block with a deterministic provider, after HTML extraction.
const fetch = load([
  take("packages/markdown-core/src/html-scanner.ts", 1, 19),
  take(web + "-attributes.ts", 5), take(web + "-thin-content.ts", 2),
  take(norm + "utf16-slice.ts"), take(web + "-utils.ts", 464, 472), take(web + ".ts", 95, 96),
  "function errorPreview(errorText) { let detail = errorText;",
  take(web + ".ts",701,701), "return detail;}",
  "async function select(body, extracted, alternate, headers) {",
  "let thinContentWarning, attempted = false; const finalUrl = 'https://example.invalid';",
  "const fetchProviderPayload = async (_,accept) => {attempted=true;return accept(alternate)?{text:alternate,attempted,used:'provider'}:null;};",
  "const logDebug = () => {}; const throwIfFetchAborted = () => {throw Error('fixture exception');};",
  take(web + ".ts",801,825),
  "return {text:extracted.text,attempted,used:'direct'};}",
  "async function fallback(res, alternate){const signal=undefined,url='https://example.invalid';",
  "const throwIfFetchAborted=()=>{};const fetchProviderPayload=async()=>alternate;",
  take(web + ".ts",680,685), "return res;} return res;}",
], ["select","detectThinHtmlContent","errorPreview","fallback"]);
async function page(text, alternate, script=true, headers=undefined) {
  const html = "<main>"+text+"</main>" + (script ? "<script src='stats.js'></script>" : "");
  const result = await fetch.select(html,{text},alternate,headers);
  return {reason:fetch.detectThinHtmlContent({html,text}) ?? null, attempted:result.attempted,
    used:result.used, contains_fact:result.text.includes("CODE-71")};
}
const noisy = "Navigation unimportant. ".repeat(30);
out.O3 = {
  short: await page("CODE-71".padEnd(499,"."),noisy),
  at_limit: await page("CODE-71".padEnd(500,"."),noisy),
  no_script: await page("CODE-71",noisy,false),
  with_headers: await page("CODE-71",noisy,true,{"X-Example":"demo"}),
  real_placeholder: await page("Loading...", "Rendered: CODE-71"),
};
assert.deepEqual(Object.values(out.O3).map(x=>x.contains_fact), [false,true,true,true,true]);
const prefix = "x".repeat(4100);
const a = fetch.errorPreview(prefix + "ERR_EXPIRED");
const b = fetch.errorPreview(prefix + "ERR_MISSING");
out.O4 = {length:a.length,same_preview:a === b,early_code_kept:fetch.errorPreview("ERR_MISSING" + prefix).startsWith("ERR_MISSING")};
assert.deepEqual(out.O4,{length:4000,same_preview:true,early_code_kept:true});
const direct = {ok:false,status:404,text:"retired"};
const other = {status:200,text:"cached document",extractor:"fixture"};
out.O5 = {direct, with_alternate:await fetch.fallback(direct,other),
  falls_through_without_alternate:(await fetch.fallback(direct,null)) === direct};
assert.equal(out.O5.with_alternate,other);
assert.equal(out.O5.falls_through_without_alternate,true);
console.log(JSON.stringify(out));
