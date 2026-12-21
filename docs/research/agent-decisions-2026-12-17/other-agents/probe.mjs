import { readFileSync } from "node:fs";
import { join, posix } from "node:path";
import { stripTypeScriptTypes, createRequire } from "node:module";
import { runInNewContext } from "node:vm";
import assert from "node:assert/strict";

const cache = process.argv[2];
const dep = createRequire(join(cache, "package.json"));
const { convert } = dep("html-to-text");
const { Parser } = dep("htmlparser2");
const take = (file, start, end) => readFileSync(join(cache, file), "utf8")
    .split(/\r?\n/).slice(start - 1, end).join("\n");
function run(parts, symbols, env = {}) {
    const text = parts.join("\n").replace(/^export /gm, "");
    return runInNewContext(stripTypeScriptTypes(text) + "\n({" + symbols + "})", env, {timeout:3000});
}
const g = "g/packages/core/src/tools/web-fetch.ts";
const p = "p/packages/core/src/tool/";
const edit = p+"plugin/edit.ts";
const read = p+"plugin/read.ts";
const gemini = run([
    take(g,88,107),
    "function dedup(urls){", take(g,367,367), "return uniqueUrls;}",
    "function fallback(rawContent){let textContent;", take(g,340,346), "return textContent;}",
    "function direct(html,url='https://example.org/') {",take(g,714,719),"return textContent;}",
    take(g,43,43),take(g,47,47),take("g/packages/core/src/utils/textUtils.ts",99,137),
    "function handle(res){",take(g,313,320),"}",
    "function crop(bodyBuffer){",take(g,702,705),"return text;}",
    "function errorText(bodyBuffer,status,response){",take(g,671,694),"}",
], "dedup,fallback,direct,handle,crop,errorText", {URL,convert,debugLogger:{error:()=>{}},url:"https://example.org/"});
const oc = run([
    take(p+"html-markdown.ts",2),
    take(edit,36,204),
    "function replacePreview(source,input){",take(edit,333,345),"return {replaced,replacements}}",
    take(read,335,339),
    "function* alternate(target){",take(read,209,215),"}",
],"convertHTMLToMarkdown,replacePreview,alternate",{TextEncoder,Buffer,Parser,AbsolutePath:{make:x=>x}});

const cases = {};
const reasons = ["ERR_EXPIRED","ERR_MISSING"];
const fallbackErrors = reasons.map(reason=>{
    try {gemini.handle({ok:false,status:400,statusText:"Bad Request",body:reason})}
    catch(e) {return e.message}
});
assert.equal(fallbackErrors[0],fallbackErrors[1]);
const opts = enabled=>({context:{config:{isContextManagementEnabled:()=>enabled}}});
const directErrors = (enabled,n)=>reasons.map(reason=>gemini.errorText.call(opts(enabled),Buffer.from("x".repeat(n)+reason),400,{headers:new Map()}).llmContent);
const checkPair = (enabled,n)=>{const r=directErrors(enabled,n);return {same:r[0]===r[1],has_reason:r[0].includes(reasons[0])}};
cases.G4 = {fallbackErrors,short:checkPair(false,10),long:checkPair(false,10100),managed:checkPair(true,10100)};
assert.ok(!cases.G4.short.same && cases.G4.long.same && !cases.G4.managed.same);
const marker="FINAL-CLAUSE-71";
const long=Buffer.from("x".repeat(250100)+marker);
cases.G5 = [false,true].map(enabled=>{
    const text=gemini.crop.call(opts(enabled),long);
    return {enabled,chars:text.length,marker:text.includes(marker),warning:text.includes("truncated")};
});
assert.deepEqual(cases.G5.map(x=>x.marker),[false,true]);
const big="<pre><code>"+"x".repeat(5200000)+marker+"</code></pre>";
const md=oc.convertHTMLToMarkdown(big);
cases.P4={input:Buffer.byteLength(big),output:Buffer.byteLength(md),marker:md.includes(marker),warning:md.includes("truncated")};
assert.ok(cases.P4.input<5242880 && !cases.P4.marker);
const plan = (price, seats) => "<table><tr><th>Plan</th><th>Price</th><th>Seats</th></tr><tr><td>A</td><td>"+price+"</td><td>"+seats+"</td></tr></table>";
const plans = [plan(12,3),plan(1,23)];
cases.G1 = {plans, direct:plans.map(x=>gemini.direct(x)), fallback:plans.map(x=>gemini.fallback(x))};
for (const pair of [cases.G1.direct,cases.G1.fallback]) assert.equal(pair[0],pair[1]);
const links = ["v1","v2"].map(v=>'<a href="/'+v+'/guide.pdf">Download</a>');
cases.G2 = {links, fallback:links.map(x=>gemini.fallback(x)),direct:links.map(x=>gemini.direct(x))};
assert.equal(cases.G2.fallback[0],cases.G2.fallback[1]);
assert.notEqual(cases.G2.direct[0],cases.G2.direct[1]);
const urls=["https://example.org/help","https://example.org/help/"];
cases.G3={urls,authorizedList:gemini.dedup(urls)};
assert.equal(cases.G3.authorizedList.length,1);
const canonical = ["v1","v2"].map(v=>'<html><head><link rel="canonical" href="https://example.org/'+v+'"></head><body><p>Help</p></body></html>');
cases.P1={canonical,markdown:canonical.map(h=>oc.convertHTMLToMarkdown(h))};
assert.equal(cases.P1.markdown[0],cases.P1.markdown[1]);
const src="sku=A–01\n", input={oldString:"sku=A-01",newString:"sku=A-02"};
cases.P2={src,input,exact:src.includes(input.oldString),preview:oc.replacePreview(src,input),
    control:oc.replacePreview("sku=A–01\nsku=A-01\n",input)};
assert.equal(cases.P2.exact,false);
assert.equal(cases.P2.preview.replaced,"sku=A-02\n");
assert.equal(cases.P2.control.replaced,"sku=A–01\nsku=A-02\n");
function alternative(files){
  const target={absolute:"/test/Q1 report.csv",environment:{path:posix,files:{list:function*(){return files.map(name=>({name,type:"file"}))}}}};
  return oc.alternate(target).next().value??null;
}
cases.P3={requested:"/test/Q1 report.csv",only_nbsp:alternative(["Q1\u00a0report.csv"]),ambiguous:alternative(["Q1\u00a0report.csv","Q1\u202freport.csv"])};
assert.equal(cases.P3.only_nbsp,"/test/Q1\u00a0report.csv");
assert.equal(cases.P3.ambiguous,null);
console.log(JSON.stringify(cases));
