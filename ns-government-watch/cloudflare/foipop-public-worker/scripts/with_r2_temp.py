"""Run CMD with R2 temporary S3 credentials scoped to one bucket + one release prefix.
Run inside `cf run workers-deploy --`. Never prints credential values."""
import json, os, sys, urllib.request
A = os.environ["CLOUDFLARE_ACCOUNT_ID"]; T = os.environ["CLOUDFLARE_API_TOKEN"]
bucket, prefix, cmd = sys.argv[1], sys.argv[2], sys.argv[3:]
assert prefix.startswith("releases/foipop-compact-") and prefix.endswith("/") and cmd
def call(method, path, body=None):
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{A}{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + T, "Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))["result"]
parent = call("GET", "/tokens/verify")["id"]
cred = call("POST", "/r2/temp-access-credentials", {"bucket": bucket, "parentAccessKeyId": parent,
    "permission": "object-read-write", "ttlSeconds": 3600, "prefixes": [prefix]})
os.environ.update(R2_ACCESS_KEY_ID=cred["accessKeyId"], R2_SECRET_ACCESS_KEY=cred["secretAccessKey"],
                  R2_SESSION_TOKEN=cred["sessionToken"])
print(f"r2 temp credentials: bucket={bucket} prefix={prefix} ttl=3600s", file=sys.stderr, flush=True)
os.execvp(cmd[0], cmd)
