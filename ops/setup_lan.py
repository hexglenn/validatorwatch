"""Provision a persistent self-signed server certificate for one LAN address."""
import ipaddress
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path("/etc/validatorwatch")
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def interfaces():
    rows = subprocess.check_output(["ip", "-o", "-4", "address", "show", "scope", "global"], text=True)
    for row in rows.splitlines():
        fields = row.split()
        if fields[1].startswith(("docker", "br-", "veth")):
            continue
        address = ipaddress.IPv4Interface(fields[3])
        if any(address.network.subnet_of(block) for block in PRIVATE):
            yield address


def provision(value, scope="subnet"):
    if scope not in ("subnet", "private"):
        sys.exit("Choose subnet or private for LAN access.")
    address = ipaddress.IPv4Interface(value)
    if address not in list(interfaces()):
        sys.exit("Select a private address assigned to this host, including its subnet prefix.")
    os.umask(0o077)
    config, cert, key = (ROOT / name for name in ("lan.conf", "lan.crt", "lan.key"))
    # Preserve the certificate across reinstalls until expiry or an IP change.
    previous = config.read_text().split() if config.exists() else []
    if not (previous[:1] == [str(address)] and key.exists()
            and cert.exists() and subprocess.run(["openssl", "x509", "-in", cert, "-noout",
                                                  "-checkend", "604800"]).returncode == 0):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            temp = Path(tmp)
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                            "-nodes", "-sha256", "-days", "365", "-subj", f"/CN={address.ip}",
                            "-addext", f"subjectAltName=IP:{address.ip}",
                            "-addext", "basicConstraints=critical,CA:FALSE",
                            "-addext", "extendedKeyUsage=serverAuth",
                            "-keyout", temp / key.name, "-out", temp / cert.name], check=True)
            for path in (key, cert):
                (temp / path.name).replace(path)
    # Change access scope atomically without rotating the server certificate.
    with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, delete=False) as tmp:
        tmp.write(f"{address}\n{scope}\n")
    Path(tmp.name).replace(config)
    allowed = "all private IPv4 subnets" if scope == "private" else str(address.network)
    print(f"LAN dashboard https://{address.ip}:8091 (allowed networks: {allowed})", flush=True)
    print("Verify this certificate fingerprint on your computer before entering the code.", flush=True)
    subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-fingerprint", "-sha256", "-enddate"], check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--list"]:
        for item in interfaces():
            print(item)
    elif len(sys.argv) in (2, 3):
        provision(*sys.argv[1:])
    else:
        sys.exit("Specify an IPv4 address with subnet prefix or --list.")
