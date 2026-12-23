#!/usr/bin/env python3
"""Rebuild /datasets/download ZIP packs with emails masked (C***@n***.ca, #131).

Reads each source pack, masks every text member with the Worker's own masker
(cloudflare/foipop-public-worker/src/email-mask.ts) and writes a new pack. Upload the
output under the Worker's DATASET_PACK_PREFIX (exports/packs/masked-v1/); the old
unmasked keys are left in place and are no longer served.

  python3 scripts/mask_dataset_packs.py SRC_DIR OUT_DIR
"""
import json, pathlib, subprocess, sys, zipfile

WORKER = pathlib.Path(__file__).resolve().parents[1] / "cloudflare/foipop-public-worker"
NODE = ("import { maskEmails } from %s; let s='';process.stdin.on('data',d=>s+=d);"
        "process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(s).map(maskEmails))));")
TEXT = (".csv", ".txt", ".json", ".md", ".tsv")


def mask(texts):
    script = NODE % json.dumps(str(WORKER / "src/email-mask.ts"))
    out = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", script],
                         input=json.dumps(texts), capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def main(src, dst):
    dst.mkdir(parents=True, exist_ok=True)
    for pack in sorted(src.glob("*.zip")):
        with zipfile.ZipFile(pack) as zin:
            infos = zin.infolist()
            data = {i.filename: zin.read(i) for i in infos}
        names = [i.filename for i in infos if i.filename.lower().endswith(TEXT)]
        masked = mask([data[n].decode("utf-8", "surrogateescape") for n in names])
        changed = 0
        for n, text in zip(names, masked):
            new = text.encode("utf-8", "surrogateescape")
            changed += new != data[n]
            data[n] = new
        with zipfile.ZipFile(dst / pack.name, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
            for i in infos:
                zout.writestr(i, data[i.filename], compress_type=zipfile.ZIP_DEFLATED)
        print(f"{pack.name}: {len(infos)} members, {changed} masked")


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
