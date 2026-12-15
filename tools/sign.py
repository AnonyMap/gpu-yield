"""Sign a clean standalone build with a maintainer-owned OpenSSL private key."""
import argparse
import subprocess
from build import ROOT, build

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("key", help="path to the private signing key outside the repository")
args = parser.parse_args()
source = build()
if (ROOT / "gpu-yield").read_bytes() != source:
    parser.error("rebuild gpu-yield first")
signature = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", args.key], input=source)
(ROOT / "gpu-yield.sig").write_bytes(signature)
