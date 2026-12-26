#!/usr/bin/env python3
"""Make a signed web update on the PC (run from Git Bash, so that openssl is found). Test first: lisa-test.sh.
Usage: lisa-make-update.py <private-key.pem> <agent.py built into the flashed image> <out.lisaupd>

Create the key ONCE, yourself, outside this folder (openssl asks for a passphrase; keep a copy offline):
    openssl genpkey -algorithm ed25519 -aes-256-cbc -out ~/lisa-update-private.pem
    openssl pkey -in ~/lisa-update-private.pem -pubout
Paste the base64 line of the public key into UPDATE_KEY in lisa-agent.py, then rebuild and flash the image once.
For every release raise VERSION in lisa-agent.py. The second argument is the lisa-agent.py the image was built
from, for example: git show <commit>:lisa-agent.py >/tmp/image-agent.py"""
import hashlib, json, os, re, subprocess, sys, tempfile

src = os.path.dirname(os.path.abspath(__file__))


def build(key, base_agent, out, folder=src):
    def text(path):
        with open(path, "rb") as f:
            return f.read().decode()

    agent, web = text(f"{folder}/lisa-agent.py"), text(f"{folder}/lisa-web.html")
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$', agent, re.M)[1]
    public = subprocess.run(["openssl", "pkey", "-in", key, "-pubout"], check=True, capture_output=True, text=True).stdout
    # a package whose agent carries another key (or none) would end web updates on the phone
    if f'\nUPDATE_KEY = "{public.split()[-4]}"' not in agent:
        sys.exit("UPDATE_KEY in lisa-agent.py is not the public half of this key")
    with open(base_agent, "rb") as f:
        base = hashlib.sha256(f.read()).hexdigest()
    payload = json.dumps({"version": version, "base": base, "agent.py": agent, "web.html": web}).encode()
    with tempfile.TemporaryDirectory() as tmp:
        with open(f"{tmp}/data", "wb") as f:
            f.write(payload)
        subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", key, "-rawin", "-in", f"{tmp}/data",
                        "-out", f"{tmp}/sig"], check=True)
        with open(f"{tmp}/sig", "rb") as f:
            package = f.read() + payload
    if len(package) > 2 << 20:
        sys.exit("the package is over 2 MB")
    with open(out, "wb") as f:
        f.write(package)
    return version


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    print("signed version", build(*sys.argv[1:]), "->", sys.argv[3])
