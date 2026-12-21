import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { join } from "node:path";
import { runInNewContext } from "node:vm";

const take = (file, start = 1, end = Infinity) =>
  readFileSync(join(process.argv[2], file + ".ts"), "utf8")
    .split(/\r?\n/).slice(start - 1, end).join("\n");
const core = "packages/agent-core/src/harness/";
const norm = "packages/normalization-core/src/";
const ttl = "src/agents/embedded-agent-runner/tool-result-truncation";
const utils = core + "compaction/utils";
const source = [
  take(norm + "record-coerce", 1, 3), take(norm + "record-coerce", 21, 23),
  "const asRecord=asOptionalRecord;",
  take(norm + "utf16-slice"), take(norm + "cjk-chars"),
  take(core + "session/tool-pairing-facts", 43, 81),
  take(core + "utils/truncate", 18, 27),
  take(core + "compaction/file-operations", 8),
  take(utils, 10, 11), take(utils, 34, 128), take(utils, 232, 287),
  take("packages/agent-core/src/tool-call-outcome", 247, 255),
  take(ttl, 51, 53), take(ttl, 90, 285),
  take("extensions/clawrouter/web-search-runtime", 182),
  "({serializeConversation, createFileOps, extractFileOpsFromMessages, computeFileLists,",
  "formatFileOperations, createErrorToolResult, tavilySearchCodec, pruneExpiredCacheTtlToolResults,",
  "CACHE_TTL_DEFAULT_PLACEHOLDER})",
].join("\n").replace(/^export /gm, "");
const u = runInNewContext(stripTypeScriptTypes(source), {
  Buffer, hasRuntimeContextMarker: () => false,
  wrapWebContent: text => text, freezeTrustedJsonSnapshot: Object.freeze,
  projectToolResultMessages: ({messages}) => ({messages, keys: messages.map((_, i) => String(i))}),
  recordToolResultPromptProjection: (s, key, message, mode) =>
    s.replacements.set(key, {message, cacheTtl: mode}),
  TOOL_RESULT_PROJECTION_KEY: Symbol("id"),
});
const out = {};
const textBlock = text => ({type: "text", text});
const success = text => ({
  role: "toolResult", toolName: "exec", toolCallId: "1", isError: false, content: [textBlock(text)],
});
const end = "final_verdict=approved";
for (const key of ["issues", "errors"]) {
  const raw = (key + "=0\n").padEnd(5000 - end.length, ".") + end;
  const msg = success(raw);
  const seen = u.serializeConversation([msg]);
  const item = {chars: raw.length, tailVisible: seen.includes(end),
    omission: seen.match(/\[\.\.\. .*?\]/)?.[0], originalStillPresent: msg.content[0].text === raw};
  assert.equal(item.tailVisible, key === "issues");
  assert.ok(item.originalStillPresent && item.omission);
  out["branch_summary_" + key] = item;
}
for (const kind of ["failure", "unchanged", "written"]) {
  const call = {type: "toolCall", name: "write", id: "1", arguments: {path: "report.csv", content: "x"}};
  const error = kind === "failure";
  const result = error ? u.createErrorToolResult("Permission denied")
    : {details: {changed: kind === "written"}, content: [textBlock(kind)]};
  const msg = {role: "toolResult", toolName: call.name, toolCallId: call.id, isError: error, ...result};
  const ops = u.createFileOps();
  u.extractFileOpsFromMessages([{role:"assistant", content:[call]}, msg], ops);
  const {readFiles, modifiedFiles} = u.computeFileLists(ops);
  const tag = u.formatFileOperations(readFiles, modifiedFiles).trim();
  assert.equal(tag.includes("report.csv"), kind !== "unchanged");
  out["write_" + kind] = {isError: error, details: msg.details, tag};
}
const status = "verdict=blocked";
const raw = "x".repeat(2500) + status + "x".repeat(2500);
for (const count of [1, 20]) {
  const messages = [{role: "user", content: "inspect"}];
  for (let i=0; i<count; i++) {
    messages.push({role: "assistant", content: [{type:"toolCall", id:String(i), name:"exec", arguments:{}}]},
      {...success(raw), toolCallId:String(i)});
  }
  for (let i=0; i<3; i++) {
    messages.push({role:"assistant",content:[textBlock("observed")]}, {role:"user",content:"continue"});
  }
  const projected = u.pruneExpiredCacheTtlToolResults({
    messages, settings:{ttlMs:300000, hardClear:true, placeholder:u.CACHE_TTL_DEFAULT_PLACEHOLDER,
      isToolPrunable:()=>true}, contextWindowTokens: count===1 ? 4096 : 24000,
    lastCacheTouchAt:1, now:310000, dropThinkingBlocksForEstimate:false, pruneNewRounds:true,
    projectionState:{replacements:new Map(), frozen:new Set()},
  });
  const shown = projected[2].content[0].text;
  assert.ok(!shown.includes(status) && messages[2].content[0].text.includes(status));
  assert.ok(count===1 ? shown.includes("trimmed") : shown === u.CACHE_TTL_DEFAULT_PLACEHOLDER);
  out["cache_ttl_" + count] = {message:shown.slice(shown.lastIndexOf("[")).trim(),
    verdictVisible:shown.includes(status), originalStillPresent:messages[2].content[0].text === raw};
}
const row = {url:"https://example.org", title:"policy", content:"x".repeat(4200) + status};
const [hit] = u.tavilySearchCodec.results({results:[row]},1);
assert.equal(hit.snippet.length, 4000);
assert.ok(!hit.snippet.includes(status));
out.search = {before:row.content.length, after:hit.snippet.length, keys:Object.keys(hit)};
console.log(JSON.stringify(out));
