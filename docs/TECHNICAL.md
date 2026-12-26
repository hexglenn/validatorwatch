# ValidatorWatch technical notes

Day-to-day install, the dashboard URL, and stopping or updating are in the [README](../README.md). This file is the longer reference: configuration, peers, No-IP, colors, security, troubleshooting, and development.

ValidatorWatch is a single-container status page for one PulseChain validator PC. Leave it open in a browser. It shows whether that machine, its four client containers, its public address, and its path to the internet are fine.

**Never expose either dashboard port to the public internet.** The [installer](../README.md#install) defaults to loopback on port 8090 for new setups. LAN monitoring is opt-in. Optional LAN HTTPS on 8091 is configured separately. [Verify dashboard access](#verify-dashboard-access) before use.

Starting containers, installing updates and rebooting require the optional host helper and confirmation. Monitoring requires no login. The dashboard includes the following readings.

- A color banner: green healthy, lime notice, yellow warning, red down. Gray means that check could not be measured.
- Host CPU, memory, disk free (the chain-data volume when it can be found), load, uptime, and network throughput. CPU and memory keep a short sparkline.
- Public IP, plus whether that address has changed since it was first recorded, and TCP latency to Cloudflare (`1.1.1.1`), Google (`8.8.8.8`), and Quad9 (`9.9.9.9`). An optional hostname check compares the public IPv4 address with a dynamic-DNS name.
- `geth`, `beacon`, `validator`, and `mev-boost`: running or not, uptime, restarts, CPU, memory, and the last 25 log lines. Error lines are highlighted. Routine peer-dial noise is left out of that tail: failed reconnects, dial backoff, and peer connection refused. Sync, database, crash, and attestation lines stay. If the tail is only that noise, the card says there are no recent actionable log lines.
- Execution, beacon, and mev-boost chain checks when those ports answer.

The page refreshes every 10 seconds. A failed check is shown as unknown or warning. It does not crash the page.

## Quick start

Use the [README installation instructions](../README.md#install). For an existing checkout, check `BIND_ADDRESS=127.0.0.1` in `.env` and review any existing HTTPS configuration before rebuilding.

```bash
docker compose down && docker compose up -d --build
```

Open `http://127.0.0.1:8090` on the host or use [SSH forwarding](../README.md#local-or-ssh-access).

The same container without compose:

```bash
docker run -d --name validatorwatch --restart unless-stopped \
  --network host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v validatorwatch-data:/data \
  -v /:/host:ro \
  -e HOST_ROOT=/host \
  -e HOST_PROC=/host/proc \
  -e BIND_ADDRESS=127.0.0.1 \
  -e PORT=8090 \
  validatorwatch:local
```

Stop it with `docker rm -f validatorwatch` or `docker compose down`.

Check the API from this host.

```bash
curl -fsS http://127.0.0.1:8090/api/health
curl -fsS http://127.0.0.1:8090/api/status
```

`network_mode: host` is the supported setup. The clients listen on `127.0.0.1`, and the public-IP check should be the host's address. Do not add a `ports:` key to this service while it uses host networking.

## Add it to an existing validator compose file

Paste a second service next to geth, beacon, validator, and mev-boost. Keep their networks as they are. This service uses the host network so it can see localhost RPC ports and the Docker socket.

```yaml
  validatorwatch:
    image: validatorwatch:local
    container_name: validatorwatch
    restart: unless-stopped
    network_mode: host
    environment:
      BIND_ADDRESS: 127.0.0.1
      PORT: "8090"
      HOST_ROOT: /host
      HOST_PROC: /host/proc
      CONTAINER_GETH: geth
      CONTAINER_BEACON: beacon
      CONTAINER_VALIDATOR: validator
      CONTAINER_MEVBOOST: mev-boost
      GETH_RPC: http://127.0.0.1:8545
      BEACON_API: http://127.0.0.1:3500
      MEV_BOOST_URL: http://127.0.0.1:18550
      DDNS_HOSTNAME: ""
      WAN_STATE_PATH: /data/wan.json
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - validatorwatch-data:/data
      - /:/host:ro
```

`validatorwatch-data` is a named volume. Declare it at the bottom of the compose file (`volumes: validatorwatch-data:`). The public-IP history file lives there.

Build the image on that machine first (`docker build -t validatorwatch:local .`), or load it with `docker load`. Compose will not pull `validatorwatch:local` from a registry.

If the stack is started with `docker run` scripts instead of compose, run the `docker run` command above after the clients are up. Do not fold it into a client start script unless you want this page to be part of that boot path.

Container names that differ from `geth`, `beacon`, `validator`, and `mev-boost` go in the matching `CONTAINER_*` variable. Several validator clients on one host can be a comma-separated list:

```bash
CONTAINER_VALIDATOR=validator-alice,validator-bob
```

Each name gets its own card.

## Prysm Pulse hosts

Defaults for PulseChain Prysm

| Check | Default in this app | Typical Prysm |
| --- | --- | --- |
| Beacon REST | `http://127.0.0.1:3500` | `http://127.0.0.1:3500` |
| Execution HTTP | `http://127.0.0.1:8545` | often not open; set `GETH_IPC` to the socket |
| mev-boost | `http://127.0.0.1:18550` | `http://127.0.0.1:18550` |
| This page | `0.0.0.0:8090` | Keep separate from beacon metrics |

Example, with the host root mounted at `/host`:

```bash
PORT=8090 \
BEACON_API=http://127.0.0.1:3500 \
GETH_IPC=/host/home/validator/blockchain/geth.ipc \
DATA_DIR=/host/home/validator/blockchain \
docker compose up -d
```

If `GETH_IPC` is empty and HTTP on `8545` does not answer, the app looks for `geth.ipc` under the mounted host root: `blockchain/geth.ipc`, the usual geth data directories, and `blockchain/geth.ipc` inside each home directory. The IPC file is often mode `0600` and owned by root, so the container runs as root. An unreachable execution or beacon port stays on its card as unknown. The banner does not go red only because a port is closed.

## k3s

These manifests are for a node that should show **its own** Docker containers. They do not reach containers on a different machine. On a host that is not a Kubernetes node, use Docker Compose instead.

k3s runs containerd. `docker.sock` is absent unless Docker is installed on that node as well. On a containerd-only node, remove the `docker-sock` volume and volumeMount from `k8s/deployment.yaml` before apply. Container cards then stay unknown. Host, disk, WAN, and chain cards still work. Leaving the socket mount in place on a node without Docker keeps the pod from starting (`hostPath` type `Socket` will not invent a directory).

Build on a machine with Docker, import onto the node that will run the pod, then pin `nodeName` in the Deployment to that node:

```bash
docker build -t validatorwatch:local .
docker save validatorwatch:local | ssh <node> 'sudo k3s ctr -n k8s.io images import -'
# The imported name should be docker.io/library/validatorwatch:local.
# Uncomment nodeName in k8s/deployment.yaml, then:
kubectl apply -k k8s/
```

`kubectl apply -f k8s/namespace.yaml -f k8s/deployment.yaml -f k8s/service.yaml` is the same set.

The Deployment uses `hostNetwork` and `BIND_ADDRESS=0.0.0.0`, so the page is on that node's LAN address at port 8090. Do not publish the port on the WAN. Probes still call `127.0.0.1`, which answers because `0.0.0.0` includes loopback. Set `BIND_ADDRESS=127.0.0.1` if the page should stay on the node only, then reach it with an SSH tunnel:

```bash
ssh -L 8090:127.0.0.1:8090 <node>
```

The pod mounts the node root at `/host` so disk numbers are the node's disks. That mount can read the node's files. A narrower `hostPath` plus `DATA_DIR` is enough when you only care about one chain directory.

Chain RPC defaults are `127.0.0.1` inside the pod network namespace, which with `hostNetwork` is the node. Ports bound only on `127.0.0.1` of a *different* machine are not visible here.

## Configuration

Copy `.env.example` to `.env` next to `docker-compose.yml`. Compose picks those values up for the `${VAR:-default}` lines. An empty or invalid number keeps the default.

| Variable | Default | Purpose |
| --- | --- | --- |
| `BIND_ADDRESS` | `127.0.0.1` in Compose | IP to listen on. Must be an address, not a hostname. `0.0.0.0` is every interface. `127.0.0.1` keeps the page on this machine. |
| `HTTP_LAN_ONLY` | `1` for new installer choices | HTTP accepts loopback and private IPv4 peers only. Existing deployments without this setting keep their previous policy until you select a new access mode. |
| `PORT` | `8090` | HTTP port. |
| `CONTAINER_GETH` | `geth` | Execution container name. |
| `CONTAINER_BEACON` | `beacon` | Beacon container name. |
| `CONTAINER_VALIDATOR` | `validator` | Validator container name. Comma-separated for more than one. |
| `CONTAINER_MEVBOOST` | `mev-boost` | mev-boost container name. |
| `GETH_RPC` | `http://127.0.0.1:8545` | Execution HTTP JSON-RPC. Set `off` to skip HTTP. |
| `GETH_IPC` | empty | Unix socket. When set, HTTP is not used. |
| `BEACON_API` | `http://127.0.0.1:3500` | Beacon REST root. Set `off` to skip. |
| `GETH_P2P_PORT` | `30303` | Execution P2P port named in the port-forward hint. Comma-separate extras. |
| `BEACON_P2P_PORT` | `12000,13000` | Consensus P2P ports named on the card and in the hint. Comma-separate to change the list. |
| `MEV_BOOST_URL` | `http://127.0.0.1:18550` | mev-boost base URL. Status is `GET /eth/v1/builder/status`. |
| `DATA_DIR` | empty | Chain data directory as seen inside the container. Empty auto-detects a `blockchain` or geth mount under `HOST_ROOT`. |
| `HOST_ROOT` | `/host` when that mount exists | Host filesystem root inside the container. |
| `HOST_PROC` | `$HOST_ROOT/proc` or `/proc` | `/proc` to read for CPU, memory, and load. |
| `REFRESH_SECONDS` | `10` | Page refresh. Clamped to 5–120. |
| `HTTP_TIMEOUT` | `4` | Timeout for RPC, WAN, and TCP checks, in seconds. |
| `LOG_LINES` | `25` | Log lines requested per container. Clamped to 5–100. Peer-dial noise is omitted from what is shown. |
| `DDNS_HOSTNAME` | empty | Optional No-IP or other dynamic-DNS name. Empty disables the hostname check. |
| `WAN_STATE_PATH` | `/data/wan.json` | File that remembers the last different public address. |

`/api/status` is the whole snapshot. `/api/health` is only `{"status":"ok"}` for probes.

## Public IP history

Each fresh public-IP lookup is compared with the last address in `WAN_STATE_PATH`. The compose file keeps that file on the `validatorwatch-data` volume, so a recreate does not wipe it. A successful lookup is reused for one minute, so the IP services are not called on every page refresh. The three TCP checks still run on each refresh. The first address stored is a baseline, not a change. The Public IP card then says "Unchanged since …". A later different address says "Changed from … at …". A failed lookup that shows the last known address does not count as a new sample.

For about 10 minutes after a change, that sentence is also a banner alert. The note remains after the alert drops. The page does not call an address static or dynamic. It only reports whether the address it has seen has changed.

## Optional hostname check

Set `DDNS_HOSTNAME` to a No-IP hostname or any other dynamic-DNS name. Leave it empty and the card stays unchanged: no hostname pill, and the banner does not mention DNS. The app resolves the name at most once a minute and compares those IPv4 answers with the current public IPv4 address. Several A records count as a match when the public address is one of them.

| Pill | Meaning |
| --- | --- |
| `name match` | The public IPv4 address is one of the name's A records. |
| `name mismatch` | It is not. The banner stays yellow until the name catches up. |
| `name DNS failed` | The lookup failed, or it returned only a private address. This is a note. It does not mark the internet down. |

This check does not call No-IP's update API and it does not store a username, password, or update key. To have No-IP update the name, use the official client below.

## Peers and port forwarding

The Execution card asks geth for `admin_peers` on `GETH_RPC` (or the IPC socket when that is what answers). That list includes direction. If the admin API is disabled, the card uses `net_peerCount` and shows only the total. The Consensus card reads `/eth/v1/node/peers` for direction and falls back to `/eth/v1/node/peer_count` for a total. A closed API shows `Peers: unknown` and still names the configured P2P port. Nothing here crashes the page.

A line looks like `Peers: 14 (in: 2 / out: 12)` when direction is known. The Consensus card lists both default ports, `P2P ports 12000 / 13000`. When outbound peers are present and inbound stays at 0 for three checks in a row, the banner turns yellow: `No inbound peers – check port forwarding on 30303 / 12000 / 13000`, using `GETH_P2P_PORT` and `BEACON_P2P_PORT`. The app cannot see firewall rules. This is only that signal. A total with no direction does not raise it.

## Optional: Keep a No-IP hostname updated

ValidatorWatch reads the public IP and, when `DDNS_HOSTNAME` is set, resolves that name. It does not update No-IP. People who do not use No-IP can skip this section. The default `docker compose up -d` does not start an updater.

No-IP publishes an official Dynamic Update Client image, `ghcr.io/noipcom/noip-duc:latest`. A DDNS Key is the account to use. With a key, set the hostname to `all.ddnskey.com` and the client updates every name on that key. A single hostname works in `NOIP_HOSTNAMES` instead when you want only one name updated.

Create `noip-duc.env` next to `docker-compose.yml` and restrict it to the owner (`chmod 600`). Do not commit it.

```bash
NOIP_USERNAME=your-ddns-key-user
NOIP_PASSWORD=your-ddns-key-password
NOIP_HOSTNAMES=all.ddnskey.com   # or a specific hostname
```

Run the official container by itself:

```bash
docker run -d --name noip-duc --restart=unless-stopped --env-file noip-duc.env ghcr.io/noipcom/noip-duc:latest
```

Or uncomment the `noip-duc` service in `docker-compose.yml`. It is commented out so a normal start leaves it alone. After it is uncommented, one command starts ValidatorWatch and the updater:

```yaml
  noip-duc:
    image: ghcr.io/noipcom/noip-duc:latest
    container_name: noip-duc
    env_file:
      - noip-duc.env
    restart: unless-stopped
```

```bash
docker compose up -d
```

The service publishes no ports. Official setup, including IPv6, is documented at <https://www.noip.com/support/knowledgebase/ip-linux-duc-docker>.

## What the colors mean

Green: the check is in range (container running, disk under 85% used, beacon sync distance at most 2, internet probes up and under 500 ms).

Yellow: disk at least 85% used, CPU or memory at least 85%, load at least 2.5 per core, container restarting or with 5 or more restarts, only some internet probes up, execution still syncing, beacon syncing or distance above 2, mev-boost answering with a non-200 status, the optional hostname does not match the public IP, or inbound peers stay at 0 while outbound peers exist. A public-IP change is yellow for about 10 minutes.

Red: a configured container is missing or exited, disk at least 95% used, CPU or memory at least 95%, beacon execution client offline or sync distance above 16, or every internet probe failed.

Unknown is not red. A closed `8545` or a missing Docker socket stays on that card and is listed under the banner as a note. The banner turns red only for a measured failure.

Disk alerts use the host mount, not the container's own writable layer. If `/` is not mounted at `/host`, the disk card says so and does not raise a disk alert.

## Security

For an unprivileged backend, see [basic monitoring without Docker access](../README.md#basic-monitoring-without-docker-access). The dedicated account and OS permissions provide isolation. Omitting the Python Docker SDK alone does not revoke an account’s existing access. The standard Compose and Kubernetes examples both run as root.

**Never expose HTTP 8090, HTTPS 8091 or a custom dashboard port to the internet.** Keep validator peer traffic separate. No dashboard access is needed for other validators to communicate with your node.

- Use a dedicated validator network or VLAN. Deny management connections from general-purpose PCs, guests and IoT devices. Permit only a trusted admin device. A VLAN needs routing and firewall rules to isolate it. Check VPN routes and source NAT too.
- Monitoring has no login. A reachable dashboard reveals operational and financial details. The browser privacy toggle and same-origin protections cannot prevent a direct request for the normal API. Plain HTTP can be read or modified in transit. Use SSH or fingerprint-verified HTTPS.
- The optional helper accepts a reusable confirmation code over loopback HTTP or configured LAN HTTPS. Anyone with the code and an allowed connection could initiate updates, start eligible containers or reboot the host. Treat an unexpected certificate change as a reason to stop and verify on the host.
- The container reads the host filesystem through `/host` and has [Docker daemon access](https://docs.docker.com/engine/security/). A read-only socket mount does not enforce read-only Docker API operations. Compromise of this service could compromise the entire validator host. Review code and dependencies, and keep the host patched.
- The k3s Deployment drops the service-account token (`automountServiceAccountToken: false`). It does not need the Kubernetes API.

### Verify dashboard access

The installer binds local HTTP to 127.0.0.1. LAN mode uses 0.0.0.0 and checks the actual connecting IPv4 address against loopback and the three RFC 1918 ranges. A proxy or NAT gateway can appear as a trusted client. This check does not replace the firewall. Direct Python launches outside Compose must set BIND_ADDRESS explicitly for local-only access.

The supplied Linux Compose file uses [host networking](https://docs.docker.com/engine/network/drivers/host/). Docker [creates no filtering rules for this mode](https://docs.docker.com/engine/network/packet-filtering-firewalls/). Check the host input firewall and router separately. Skipping router forwarding alone leaves LAN routes intact. A public interface, permissive cloud firewall or public proxy can expose a service without a router port forward.

1. For local-only HTTP, set `BIND_ADDRESS=127.0.0.1` in `~/validatorwatch/.env` and run `cd ~/validatorwatch && docker compose up -d`. If LAN HTTPS was enabled, turn off just that listener with the commands below. They preserve the local helper and code.

   ```bash
   cd ~/validatorwatch &&
   sudo mv /etc/validatorwatch/lan.conf /etc/validatorwatch/lan.disabled &&
   docker compose restart validatorwatch
   ```

2. Check the actual listening addresses and the active firewall. Adjust the ports if customized.

   ```bash
   sudo ss -ltnp '( sport = :8090 or sport = :8091 )'
   sudo ufw status verbose
   ```

   For local-only access expect `127.0.0.1:8090` and no listener on 8091. A wildcard such as `0.0.0.0`, `*` or `[::]` listens beyond loopback. Inactive UFW provides no protection of its own. Check whichever firewall actually manages this host, including IPv6. Before changing remote firewall policy, preserve SSH access and the required validator peer ports.

3. For optional direct LAN HTTPS, keep HTTP local. With [UFW](https://ubuntu.com/server/docs/how-to/security/firewalls/) already active, default incoming deny and no broader allow rules, this example permits a single admin computer. Replace both example addresses. Do not enable UFW blindly over SSH.

   ```bash
   sudo ufw allow proto tcp from 192.168.20.10 to 192.168.30.20 port 8091
   ```

4. From a device that should be blocked, try both URLs using the validator's LAN address. Neither should connect. A page, HTTP error or certificate prompt means the listener is reachable. Review any broader rules, router mappings, reverse proxies and public tunnels. Confirm the intended access still works from the admin device.

## Troubleshooting

**The page does not load.** Rebuild and replace the container so it picks up the bind:

```bash
docker compose down && docker compose up -d --build
```

`docker ps` should show `validatorwatch`. `docker logs validatorwatch` prints `listening on 0.0.0.0:8090` unless you set another `BIND_ADDRESS`. `curl -fsS http://127.0.0.1:8090/api/health` should return JSON. A bind error usually means the port is taken.

**Another machine gets connection refused or a timeout.** This is expected for local-only HTTP. Use [SSH forwarding](../README.md#local-or-ssh-access) or [verify dashboard access](#verify-dashboard-access) before changing network rules.

**Port 8090 is already in use.** Pick an available `PORT` and open that URL.

**Every container card says unknown.** The socket is missing or not readable. The note under the banner says which. The process needs to be root or in the host's `docker` group. On k3s without Docker, this is expected until you remove the socket mount.

**A container card says missing.** The name does not match `docker ps`. Set `CONTAINER_GETH` and the other name variables. Names are exact.

**Execution or beacon says connection refused.** The URL is wrong for this client, or the client binds another interface. Prysm REST is port `3500`. Some execution clients have no HTTP `8545`; set `GETH_IPC` or mount the host root so the IPC socket can be found. Unknown here is a closed port, not a stopped container. Use the container card for that.

**Beacon looks unknown while the container is running.** `BEACON_API` may be misconfigured. Point it at `http://127.0.0.1:3500`.

**Public IP is unknown but the internet pills are green.** The outbound TCP checks passed and the IP services did not. The card keeps the last good address for 10 minutes and marks it "last known". Internet status does not depend on ipify.

**Internet is red.** All three TCP checks failed (Cloudflare, Google, and Quad9). One failure is yellow.

**Disk looks like a few GB and says it is the container filesystem.** `/` is not mounted on `/host`. Add the host root mount or set `DATA_DIR` to a path that exists inside the container.

**Disk did not pick the chain volume.** Set `DATA_DIR` to that directory as the container sees it (`/host/home/validator/blockchain` when the host root is mounted at `/host` and the chain data is `~/blockchain`).

**The k3s pod stays ContainerCreating.** The socket hostPath is missing. Remove that volume on a containerd node, or install and start Docker on the node you pinned.

**The Service has no endpoints that answer.** The pod is not ready, or `BIND_ADDRESS` was set back to `127.0.0.1`. Loopback does not accept traffic that arrives on the node address. Set `BIND_ADDRESS=0.0.0.0` and restart the pod.

**Styles or charts never appear.** They are served from `/static/vendor/` by this app, not from a CDN at view time. Hard-refresh. `curl -I http://127.0.0.1:8090/static/app.js` should be HTTP 200.

## Development

Python 3.12. Runtime pins are in `requirements.txt`.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/python -m app
```

The image build needs network access to PyPI once. The browser does not.

Frontend libraries (Alpine.js 3.14.9, Chart.js 4.4.9, Tailwind CSS browser runtime) are vendored under `static/vendor/` so a WAN outage does not blank the page. See `static/vendor/README.md` for versions and licenses. There is no frontend build.

## Repository

GitHub repo [hexglenn/validatorwatch](https://github.com/hexglenn/validatorwatch). The install command in the [README](../README.md) uses that URL.

`install.sh` clones `https://github.com/hexglenn/validatorwatch` unless `VALIDATORWATCH_REPO` is set:

```bash
VALIDATORWATCH_REPO='https://example.com/validatorwatch.git' ./install.sh
```

Use `VALIDATORWATCH_REPO` if you keep a different clone URL. Keep real host addresses out of committed files. The license is MIT (`LICENSE`).

## PulseChain readings

The collector reads up to 20,000 Docker log lines per running validator client once per minute, limited to three mainnet epochs and the current container run. The shorter log panel is independent. Use separate key sets on each client. A missing schedule yields an unknown machine count. A stopped client contributes zero. Configure the optional machine-wide total with `EXPECTED_VALIDATORS`. The installer replaces the old default port and beacon URL while preserving custom values.

[PulseChain parameters](https://gitlab.com/pulsechaincom/prysm-pulse/-/blob/master/config/params/mainnet_pulsechain_config.go) use 10 seconds per slot and inherit [32 slots per epoch](https://gitlab.com/pulsechaincom/prysm-pulse/-/blob/master/config/params/mainnet_config.go). That gives 270 epochs per day. The [Prysm source](https://gitlab.com/pulsechaincom/prysm-pulse/-/blob/master/validator/client/metrics.go) reports cumulative vote percentages and elapsed epochs in `Vote summary since launch`. Rates reset on client restart.

Prysm records balances before and after it [applies attestation rewards and penalties](https://gitlab.com/pulsechaincom/prysm-pulse/-/blob/master/beacon-chain/core/altair/epoch_precompute.go#L233-254). For each complete batch, subtract oldBalance from newBalance for every scheduled key. This isolates voting performance from [withdrawals](https://gitlab.com/pulsechaincom/prysm-pulse/-/blob/master/beacon-chain/core/blocks/withdrawals.go) between epochs. Net balance since launch is the separate sum of newBalance minus startBalance for the keys in the current batch. A negative net balance change alone does not prove a loss or a withdrawal.

Each client retains up to 270 consecutive complete epochs of aggregate totals in memory. Monitoring starts with the available log tail. Gaps, different key counts and restarts shorten the sample. Duplicate key prefixes or incomplete batches suppress the estimate. Daily voting rewards equal average reward per epoch times 270. Let r be the sum of all voting deltas divided by the sum of pre-transition balances across sampled epochs. Hypothetical APY is ((1+r)^98,550 − 1) × 100 percent. Short samples can fluctuate sharply. These figures exclude block proposals, sync committees, tips and MEV.

For one client, `VALIDATOR_METRICS_PORT` defaults to 8081. Set it to 0 to disable collection. The collector queries only loopback and reads the [validator_statuses gauge](https://gitlab.com/pulsechaincom/prysm-pulse/-/blob/master/validator/client/metrics.go). Only counts are returned. Reported keys include unknown, deposited, pending, active, exiting and other statuses. Prysm can retain obsolete metrics after a wallet change. Check that the total matches your wallet or set `EXPECTED_VALIDATORS` manually. The dashboard suppresses automatic totals if active plus exiting differs from the scheduled count. Keep the metrics endpoint private.

ValidatorWatch reads the host’s /etc/os-release or /usr/lib/os-release for display names. Distribution detection does not change the package backend. Ubuntu and compatible hosts report pending packages via `/var/lib/update-notifier/updates-available` and reboot requests via `/run/reboot-required` under the host mount. Missing or unrecognized English update counts display as unavailable. Monitoring never runs apt or triggers a reboot automatically. Cache age measures file modification time.

## Price and reward interpretation

The public price requests contain no validator keys or wallet addresses. The service caches results for five minutes and omits conversions after 30 minutes. CoinGecko supplies its update timestamp. The DEX Screener fallback uses the response date and the highest-liquidity WPLS pool paired with bridged USDC on PulseChain. The response date does not establish the last trade time. The quoted value can differ from an executable price.

Consensus withdrawals reduce the validator balance and pay the withdrawal address. Execution tips and builder payments can go to the configured fee recipient. The addresses may differ. The dashboard does not read either wallet or include those receipts in voting estimates. Do not add withdrawn principal or previously counted rewards to earnings again.

## Reboot helper

The optional [systemd socket](https://www.freedesktop.org/software/systemd/man/252/systemd.socket.html) listens on a root-only Unix socket under /run, reachable via the existing /host bind mount. No sudoers changes or privileged container are needed. The Docker socket already provides root-equivalent access. Only run trusted code on this machine. Never expose the management path through a reverse proxy.

The browser requires a loopback HTTP URL or the configured HTTPS LAN address, an exact same-origin POST and confirmation header. A second Uvicorn listener shares the main event loop and status collector. It binds only to the IPv4 address in /etc/validatorwatch/lan.conf on port 8091. The first line of lan.conf holds the assigned interface address and prefix. The optional second line is `subnet` (default for legacy files) or `private` (all three [RFC 1918 ranges](https://www.rfc-editor.org/rfc/rfc1918#section-3)). Invalid settings disable HTTPS. The Host header must match the selected IP and port exactly. Routing and firewall policy still apply. Source NAT may make clients appear to share a private gateway address. Both listeners ignore forwarding headers. Reserve the chosen IP and restrict firewall access to trusted devices. The LAN listener is independent of BIND_ADDRESS. Select local-only mode in setup to turn it off. A TLS startup failure is logged and leaves HTTP monitoring available.

Ubuntu setup requires iproute2 and OpenSSL for LAN mode. The self-signed certificate and private key stay in /etc/validatorwatch with root-only access. Certificates last 365 days and setup renews them when less than a week remains or the configured address changes. Recheck the fingerprint on renewal. The installer passes --always to the helper only after the operator accepts the restart policy changes. Docker updates apply sequentially. Check all three policies if one update fails.

 The host independently checks a random 128-bit code. The code is reusable and stored under /etc/validatorwatch with mode 0600. Only fixed roles are accepted for Start. The helper never executes a shell. Rerun setup after reviewing helper changes to install a new version. To rotate the code, run `sudo python3 -I -c 'import secrets, pathlib; pathlib.Path("/etc/validatorwatch/reboot.code").write_text(secrets.token_hex(16))'` with the existing protected file. To remove the helper and direct HTTPS, run `bash install.sh` and select option 3. To temporarily disable requests only, run `sudo systemctl disable --now validatorwatch-reboot.socket`.

Start and reboot share a nonblocking host lock. The installer pins the IDs of existing persistent containers named geth, beacon, validator and mev-boost in `/etc/validatorwatch/containers.json`. Start uses a distinct prefixed message so older helpers reject it. The helper rechecks exited status and ID, starts by ID, then inspects the running state. A positive result only describes that instant. Never blindly retry after a timeout.

Before starting the validator, the helper checks running dependencies, searches running container names and images for other validator clients, and checks the local beacon sync and genesis endpoints. It requires zero sync distance, a head at most 40 seconds old using PulseChain mainnet 10-second slots, and a non-optimistic result. Clock errors or an unavailable API can block the action. The name check can miss other signers, including native processes and remote machines. It can also flag unrelated containers. Resolve any ambiguity manually.

For reboot the helper checks that docker.service is enabled, each required container is running or exited, and auto-removal is disabled. It updates policies as needed by container ID, verifies identity again and skips exited clients during shutdown and rollback. Each verified [restart policy](https://docs.docker.com/engine/containers/start-containers-automatically/) is always. The checks cannot prove boot success. The stop timeouts are 180, 180 and 300 seconds respectively. Docker can force termination after a timeout. A failed stop or unexpected exit code aborts the reboot and triggers a best-effort restart in reverse order. MEV-Boost follows its own Docker restart policy during host shutdown.

An accepted request means the preflight succeeded. In case of interruption, inspect `sudo journalctl -u 'validatorwatch-reboot@*' --since '30 minutes ago'` and `sudo docker ps -a` before retrying. Verify execution and consensus sync before resuming signing. Never start a duplicate validator with the same keys.


## Local observations

Compose sets `HISTORY_PATH=/data/activity.sqlite3` on the existing validatorwatch-data volume. Without this variable the background sampler and history are off. With it, FastAPI shares overlapping status requests and samples again about a minute after each background collection. This includes the normal external IP, connectivity and enabled quote checks. Each observation stores a client or disk label, event type, epoch/slot/period or hour, aggregate values and first observation time. No raw logs, public keys or fee addresses are written to this table. Hourly disk and balance samples and vote records expire after 30 days. Proposal and committee records persist for the lifetime of the volume. Wallet histories use SHA-256 address digests to separate accounts. Treat the database as private since balances and known addresses can be correlated. Removing the volume loses history.

The attestation timer uses the Docker UTC timestamp of the latest Prysm submission. It excludes aggregate messages and resets on a new client launch. The ordinary tail refreshes this timestamp between larger scans. Prysm collection reads up to 20,000 recent lines from the last three epochs. Count a missed vote only when both source and target are false, all expected unique individual rows have flags, and an aggregate closes the epoch. Repeated polls update the same row. Proposer schedules use proposerCount by epoch. Submission and explicit failure messages use slots. The current committee gauge is counted for active and exiting accounts only, once per 256-epoch period for membership history. One validator metrics endpoint must agree with the schedule. A newly started monitor can first observe an existing duty mid-period. Short outages or truncated logs can hide events. No chain finality or monetary reward is inferred from a selection.

Disk readings use the first available sample each UTC hour. A least-squares line estimates GiB consumed per day from at least 18 observations spanning a full day. A flat or rising free-space trend has no predicted exhaustion date.

Wallet lookup groups case-insensitive addresses and batches eth_chainId and eth_getBalance at latest over local IPC or loopback HTTP. Only chain ID 369 is accepted. Balances are divided by 10^18. Missing readings remain unavailable. The DNS check caches answers for 60 seconds. The IP warning uses a random token scoped to the current pair so browser storage needs no IP address.

## Attestation timing

Use Docker launch time for the grace period and timestamped Prysm aggregate records to close each epoch of complete individual votes. Ignore earlier launches. No elapsed-time alert is inferred from silence. Missing evidence is unknown. The rolling windows use the log time of the completed summary because individual missed duties have no successful submission timestamp.

Let x equal scheduled validators minus one. Round each limit to the nearest integer, with exact halves rounded down. These are configurable-in-code alert policy choices calibrated to the requested examples, not network rules.

| Client uptime | Warning | Down |
| --- | --- | --- |
| Under 15 minutes | Suppressed | Suppressed |
| 15 through 30 minutes | 3 + 19x/8 misses in 25 minutes | 5 + 4x misses in 25 minutes |
| Over 30 minutes | 2 + x/12 in 15 minutes or 3 + x/5 in 60 minutes | 3 + x/2 in 318 seconds |

Fully missed consecutive epochs also trigger Warning and Down at 3 and 5 during recovery or 2 and 3 thereafter. An epoch gap breaks the streak. For a single validator this measures consecutive misses. Counts only combine samples with the same scheduled population size. Down takes precedence. Independent container and vote-quality checks still apply.

Proposal times use dated logs when available. Existing rows retain first observation time unless earlier evidence is imported. Committee history uses first observed membership in each period. Membership and proposal celebrations follow data refreshes rather than a fixed duration. Scheduled epoch and slot progression can only bound a selection when exact start or end logs are absent.

## Finalized Beacon history

The optional worker uses the configured loopback Beacon HTTP port without redirects or proxies. It resolves local Prysm keys against the head registry in batches and requires activation before the finalized checkpoint. Public keys are never returned to dashboard clients or stored by the scanner. Local Beacon access logs may record query parameters. Each history is scoped by the genesis validators root and a digest of the validator indices. Manage the SQLite file as private data.

Only complete epochs before the finalized checkpoint are processed. The scanner extends each range forward for new results and works backward to first activation, or the committee fork if later. A transaction commits matched slots or period membership counts with the range cursor. Already checked empty epochs are covered by the cursor too. The worker reads network timing from the local node. Each committee membership is dated to its period boundary, limited by activation and fork. The current period is counted once.

[Beacon REST API](https://github.com/ethereum/beacon-APIs/blob/master/beacon-node-oapi.yaml) proposer duties identify candidate slots. The worker compares canonical headers and only treats a missing slot as skipped when a later canonical block links to a parent before it. When duties cannot be retrieved it can fall back to individual headers, saving even partial epoch progress. Missing assignments suppress missed-proposal totals. When a gap blocks forward progress, the worker tries the latest finalized interval and saves earlier coverage separately. The dashboard shows the newest range and flags gaps. Counts include only fully checked ranges. Backward scans join adjacent ranges when the missing data becomes available. First inclusion always proceeds in order from activation.

With explicit opt-in, the same worker may use HTTPS to rpc-beacon.pulsechain.com for historical gaps. The client allows only whole-network history paths and checks the genesis validators root and time against the local node. It rejects optimistic responses and requires finality for historical blocks and states. Proposer schedules can omit finality, so the worker limits them to locally finalized epochs and confirms candidate headers locally. A complete schedule is trusted for excluding nonmatching slots. Public requests start at least two seconds apart across batches. Proposal reads allow 25 seconds of socket inactivity. Individual failures pause only the affected history type for one minute. Repeated gaps can extend committee or attestation retries. Network identity failures and HTTP 429 affect all public reads. The client honors Retry-After in seconds or HTTP date format. When header-only history already exists and three schedules average more than the fastest local read time, the scanner can time a complete local epoch at most once every five minutes. If faster, it uses local headers for five minutes before sampling schedules again. No redirects, custom endpoints or public key lookups are supported. The cursor stores which datasets used public results even after opt-out.

The local history reader normally spaces requests one second apart. For consecutive header reads it checks host CPU and memory counters every two seconds. With at least 45% idle CPU, under 3% I/O wait and at least 20% available memory, the limit doubles to eight reads per second. After 64 consecutive reads below 20 ms at that speed, at least 65% idle CPU, under 1% I/O wait and at least 30% free memory allow 16 reads per second. A read taking 20 ms or more drops this higher limit immediately. The scanner looks up to 32 slots ahead and caches only gaps proven by a canonical parent link. A public proposer schedule can also resume a partial epoch without repeating checkpointed slots. Missing counters or pressure restore the base rate. A header request taking 80 ms or more or raising an error triggers a 30-second slowdown. Productive accelerated batches rest for ten seconds, other batches for a minute. Three unavailable historical duty lookups trigger 15 epochs without local schedule lookups before probing again. Header checkpoints include matched events and commit every eight slots and on completion or interruption.

Repeated failures for the same historical committee or first inclusion back off from 30 minutes to six hours. A new committee period gets a fresh attempt. After a timeout the scanner avoids a second immediate state request. Block headers can continue independently.

The attestation scan works forward independently. It matches aggregation bits to committee members, accounting for the SSZ delimiter and multi-committee offsets. The first finalized inclusion stops that scan. It cannot establish the first signature or that these keys were always on this machine. Incomplete responses or unavailable historical states are never extrapolated.
