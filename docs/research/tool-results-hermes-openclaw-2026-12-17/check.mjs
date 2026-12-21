import {readFileSync} from "node:fs";
import {join} from "node:path";
import {stripTypeScriptTypes} from "node:module";
import {runInNewContext} from "node:vm";
import assert from "node:assert/strict";

const take=(file,start=1,end=Infinity)=>readFileSync(join(process.argv[2],file+".ts"),"utf8").split(/\r?\n/).slice(start-1,end).join("\n");
const utils="packages/normalization-core/src/";
const tool="src/agents/tools/";
const cr="extensions/clawrouter/web-search-runtime";
const web=tool+"web-fetch";
const code=[
  take(utils+"utf16-slice"),take(utils+"string-coerce"),take(utils+"record-coerce"),
  take(utils+"number-coercion",3,5),"const readFiniteNumber=asFiniteNumber;",
  take("src/shared/regexp"),take("src/security/external-content",9),
  take("src/web-search/runtime-error",10,20),
  take(tool+"web-search-provider-common",53,53),take(tool+"web-search-provider-common",56,63),
  take(tool+"web-search-output",99),take(tool+"web-fetch-utils",464,472),
  take(web,88,91),take(web,95,97),take(web,225,234),take(web,267,291),
  "function checkStatus(response) {",take(cr,126,128),"}",
  take(cr,182),
  "async function failure(res,payloadOverride) {",
  "const signal=undefined, url='https://example.invalid/',fetchProviderPayload=async()=>payloadOverride;",
  "const throwIfFetchAborted=()=>{},readResponseText=async(r,opts)=>({text:r.body.slice(0,opts.maxBytes)});",
  take(web,680,708),"}",
  "async function success(rawText) {let file='';const bodyMaxChars=DEFAULT_FETCH_MAX_CHARS;",
  "const payload={},params={output:{}},writePrivateTempFile=async(_,data)=>{file=data;return 'saved.txt'},formatFullOutputFooter=()=> 'saved.txt';",
  take(web,364,421),
  "return {file,wrapped};}",
  ";({checkStatus,normalizeWebSearchOutput,tavilySearchCodec,failure,success,DEFAULT_FETCH_MAX_RESPONSE_BYTES,FETCH_MAX_RESPONSE_BYTES_MAX})"
].join("\n").replace(/^export /gm,"");
const u=runInNewContext(stripTypeScriptTypes(code),{URL,Buffer,randomBytes:n=>Buffer.alloc(n,7)},{timeout:3000});
const out={};
const reasons=["invalid_region","missing_query"];
const responses=reasons.map(reason=>({ok:false,status:400,body:JSON.stringify({reason}),headers:new Map([["content-type","application/json"]])}));
out.clawrouter=responses.map(res=>{try{u.checkStatus(res)}catch(e){return e.message}});
assert.equal(out.clawrouter[0],"ClawRouter search failed (HTTP 400)");
assert.equal(out.clawrouter[0],out.clawrouter[1]);
for (const n of [0,4100]){
 const errors=[];
 for (const res of responses){
  try{await u.failure({...res,body:"x".repeat(n)+res.body},null)}catch(e){errors.push(e.message)}
 }
 assert.equal(errors.length,2);
 assert.ok(errors.every(s=>s.includes("Web fetch failed (400)")));
 const same=errors[0]===errors[1];
 const reasonVisible=errors.every((e,i)=>e.includes(reasons[i]));
 assert.equal(same,n>0);
 assert.equal(reasonVisible,n===0);
 out["web_fetch_error_prefix_"+n]={same,reasonVisible};
}
const alt={status:200,text:"alternate source",extractor:"fixture"};
assert.equal(await u.failure(responses[0],alt),alt);
out.web_fetch_fallback=alt;

const marker="EXACT-CLAUSE-61";
function at(pos,size){return "x".repeat(pos)+marker+"y".repeat(size-pos-marker.length)}
for (const [size,pos] of [[250000,125000],[2100000,2050000]]){
 const {file,wrapped}=await u.success(at(pos,size));
 const info={inline:wrapped.text.includes(marker),inSavedCopy:file.includes(marker),
    storedChars:wrapped.spill.chars,partial:!!wrapped.spill.truncated,overDefaultInputCap:size>u.DEFAULT_FETCH_MAX_RESPONSE_BYTES};
 assert.equal(info.inSavedCopy,size===250000);
 assert.ok(!info.inline && info.partial===info.overDefaultInputCap && size<u.FETCH_MAX_RESPONSE_BYTES_MAX);
 out["web_fetch_success_"+size]=info;
}
const normalize=result=>u.normalizeWebSearchOutput({provider:"fixture",query:"rain",result});
const makeRow=content=>({url:"https://example.org/article",title:"item",content});
const before={results:[makeRow(at(4200,4500))]};
const tavily=u.tavilySearchCodec.results(before,1);
const result=normalize({results:tavily});
assert.equal(result.kind,"results");
assert.equal(result.truncated,undefined);
assert.ok(!JSON.stringify(result).includes(marker));
out.clawrouter_tavily={inSnippet:JSON.stringify(tavily).includes(marker),inResult:JSON.stringify(result).includes(marker),flag:result.truncated??null};
const answer=normalize({content:at(20500,21000)});
assert.ok(answer.truncated && !JSON.stringify(answer).includes(marker));
out.web_search_answer={kind:answer.kind,truncated:answer.truncated,inResult:answer.content.includes(marker)};
const longError=normalize({error:at(2500,2600)});
assert.ok(longError.kind==="error" && !longError.message.includes(marker));
out.web_search_error={kind:longError.kind,inResult:longError.message.includes(marker)};
console.log(JSON.stringify(out));
