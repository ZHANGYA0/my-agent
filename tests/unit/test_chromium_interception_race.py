"""Exercise the actual Node request guard without network or a benchmark fixture."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from my_agent.tools.adapters.chromium_interaction import (
    _NODE_SCRIPT,  # pyright: ignore[reportPrivateUsage]
)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node")
@pytest.mark.parametrize(
    ("allowed", "code", "message", "expected_error"),
    [
        (True, None, None, False),
        (False, None, None, False),
        (True, -32602, "Invalid InterceptionId.", False),
        (False, -32602, "Invalid InterceptionId.", False),
        (True, -32602, "Invalid parameters", True),
        (False, -32000, "Access denied", True),
        (True, -32000, "Invalid InterceptionId.", True),
    ],
)
def test_request_guard_only_ignores_vanished_interceptions(
    allowed: bool,
    code: int | None,
    message: str | None,
    expected_error: bool,
) -> None:
    scenario = json.dumps({"allowed": allowed, "code": code, "message": message})
    script = (
        _NODE_SCRIPT
        + "\nconst scenario="
        + scenario
        + r""";
const calls=[];
const client={send:async(method,params)=>{
  calls.push({method,params});
  if(scenario.code!==null){
    const error=new Error(scenario.message);
    error.protocolError={code:scenario.code,message:scenario.message};
    error.protocolMethod=method;throw error;
  }
}};
let failed=false;
try {await handleRequestPaused({method:'Fetch.requestPaused',params:{
  requestId:'canceled-request',request:{url:scenario.allowed
    ?'https://allowed.example/movie':'https://other.example/movie'}
}},client,{allowedDomains:['allowed.example']});}
catch {failed=true;}
await handleRequestPaused({method:'Network.loadingFinished',params:{}},client,{});
process.stdout.write(JSON.stringify({failed,calls}));
"""
    )
    result = subprocess.run(
        [shutil.which("node") or "node", "--input-type=module", "-"],
        input=script,
        text=True,
        capture_output=True,
        timeout=10,
        check=True,
    )
    observation = json.loads(result.stdout)
    assert observation["failed"] is expected_error
    assert observation["calls"] == [
        {
            "method": "Fetch.continueRequest" if allowed else "Fetch.failRequest",
            "params": {"requestId": "canceled-request"}
            | ({} if allowed else {"errorReason": "BlockedByClient"}),
        }
    ]
